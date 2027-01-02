"""Regression tests for Tick 11 SQL, k>=11 suppression, graph-link, and copy-honesty fixes."""

from __future__ import annotations

import json
import math
from pathlib import Path

import duckdb
from test_answer_tables import add_functions, answer_sql

import catalog_links

ROOT = Path(__file__).resolve().parent.parent


def _duck_sql(name: str) -> str:
    return (
        answer_sql(name)
        .replace("'$3-$1-$2'", r"'\3-\1-\2'")
        .replace("LIKE '%\\_general'", "LIKE '%\\_general' ESCAPE '\\'")
    )


def _contract(name: str) -> dict:
    return json.loads((ROOT / "answers" / "contracts" / f"{name}.json").read_text("utf-8"))


def _sql_rule(name: str, rule_id: str) -> str:
    for rule in _contract(name)["schema"][0]["quality"]:
        if rule["id"] == rule_id:
            return rule["query"]
    raise AssertionError(f"Missing rule {rule_id!r} in contract {name!r}")


def _setup_empty_mail_sources(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE MACRO regexp_like(s, p) AS regexp_matches(s, p)")
    add_functions(con, "election_day", "reported", "share", "unless")
    con.execute(
        """
        CREATE TABLE mail_ballots_by_status (
          "Year" BIGINT, election_id VARCHAR, election_date VARCHAR, "State_Abbr" VARCHAR,
          county_fips_2022 VARCHAR, county_name VARCHAR, mail_channel VARCHAR,
          issuance_regime VARCHAR, source_granularity VARCHAR, source_dataset_id VARCHAR,
          ballots DOUBLE, is_requested BOOLEAN, is_issued BOOLEAN, is_mailed BOOLEAN,
          is_returned BOOLEAN, is_flagged BOOLEAN, is_cured BOOLEAN, is_substituted BOOLEAN,
          is_counted BOOLEAN, is_rejected BOOLEAN, is_undeliverable BOOLEAN, is_spoiled BOOLEAN,
          is_outstanding BOOLEAN, is_excluded_dropbox BOOLEAN, is_excluded_uocava BOOLEAN,
          defect VARCHAR, days BIGINT, days_out DOUBLE, is_all_suppressed BOOLEAN
        );
        CREATE TABLE jurisdictions (
          eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, county_fips_2022 VARCHAR,
          mail_trans_tot DOUBLE, mail_ret DOUBLE, mail_cure_tot DOUBLE, mail_cure_count DOUBLE,
          mail_inperprov DOUBLE, mail_count DOUBLE, mail_rej_tot DOUBLE, mail_undel DOUBLE,
          mail_spoil DOUBLE, mail_unret DOUBLE, mail_rej_late DOUBLE, mail_rej_postmark DOUBLE,
          mail_rej_nomatchsign DOUBLE, mail_rej_novotersign DOUBLE, mail_rej_nowitnsign DOUBLE,
          mail_rej_unofenvel DOUBLE, mail_rej_missballot DOUBLE, mail_rej_nosecrenvel DOUBLE,
          mail_rej_multballot DOUBLE, mail_rej_unsealenvel DOUBLE, mail_rej_noaddress DOUBLE,
          mail_rej_noreqdoc DOUBLE, mail_rej_noeosign DOUBLE,
          wrong_row VARCHAR, wrong_county VARCHAR
        );
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE florida_mail_ballots (
          "Year" BIGINT, election_number VARCHAR, election_date VARCHAR,
          county_fips_2022 VARCHAR, county_name VARCHAR, stat_type VARCHAR, grand_total DOUBLE
        );
        CREATE TABLE pennsylvania_mail_totals (
          "Year" BIGINT, county_fips_2022 VARCHAR, county_name VARCHAR, election_type VARCHAR,
          total_ballots DOUBLE, returned_ballots DOUBLE, recorded_ballots DOUBLE,
          cancelled_ballots DOUBLE
        );
        CREATE TABLE california_mail_ballots (
          "Year" BIGINT, election VARCHAR, county_fips_2022 VARCHAR, county_name VARCHAR,
          vbm_issued DOUBLE, vbm_returned DOUBLE, vbm_accepted DOUBLE, vbm_rejected DOUBLE,
          rej_not_received_on_time DOUBLE, rej_non_matching_signature DOUBLE,
          rej_no_voter_signature DOUBLE, rej_ballot_missing_from_envelope DOUBLE,
          rej_multiple_ballots_in_envelope DOUBLE, rej_missing_or_incorrect_address DOUBLE,
          rej_no_id_provided DOUBLE, rej_voter_already_voted DOUBLE,
          rej_contact_county_other DOUBLE
        );
        CREATE TABLE mail_elections (
          "State_Abbr" VARCHAR, election_id VARCHAR, election_date VARCHAR, label VARCHAR
        );
        """
    )


def test_nc_ballot_level_panel_k11_primary_and_complementary() -> None:
    con = duckdb.connect(":memory:")
    _setup_empty_mail_sources(con)
    con.execute(
        """
        CREATE TABLE north_carolina_mail_ballots AS SELECT * FROM (VALUES
          -- 37001: healthy large county with true zeros (must stay visible, zeros preserved)
          (2024, '2024-11-05', '37001', 'ALAMANCE', 'domestic_mail',
           1000.0, 900.0, 700.0, 40.0, 15.0, 0.0, 680.0, 20.0, 50.0, 50.0,
           20.0, 0.0, 0.0, 0.0, 0.0, 680, 0.2, 0.5, 0.8, 0.95, 0.05, 5.0),
          -- 37003: small outcome (returned=5, accepted=4, rejected=1)
          (2024, '2024-11-05', '37003', 'ALEXANDER', 'uocava_mail',
           20.0, 20.0, 5.0, 0.0, 0.0, 0.0, 4.0, 1.0, 0.0, 0.0,
           1.0, 0.0, 0.0, 0.0, 0.0, 5, 0.2, 0.4, 0.6, 0.8, 0.2, 6.0),
          -- 37005: small rejected=3 hidden alongside returned=100, counted=97
          (2024, '2024-11-05', '37005', 'ALLEGHANY', 'domestic_mail',
           200.0, 180.0, 100.0, 12.0, 0.0, 0.0, 97.0, 3.0, 30.0, 30.0,
           3.0, 0.0, 0.0, 0.0, 0.0, 80, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- 37007: small rej_postal_late=2 hidden with ALL 5 rej_* siblings AND by_t0/after_t0 (rejected=22 visible)
          (2024, '2024-11-05', '37007', 'ANSON', 'domestic_mail',
           500.0, 450.0, 300.0, 35.0, 0.0, 0.0, 278.0, 22.0, 50.0, 50.0,
           2.0, 0.0, 0.0, 20.0, 0.0, 270, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- 37009: small undeliverable=4 hides undeliverable, spoiled, and outstanding together
          (2024, '2024-11-05', '37009', 'ASHE', 'domestic_mail',
           1000.0, 900.0, 800.0, 30.0, 0.0, 0.0, 780.0, 20.0, 4.0, 50.0,
           0.0, 0.0, 0.0, 20.0, 0.0, 780, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- 37011: small undated gap (100 returned - 95 dated = 5) hides arrival curve
          (2024, '2024-11-05', '37011', 'AVERY', 'domestic_mail',
           500.0, 450.0, 100.0, 30.0, 0.0, 0.0, 85.0, 15.0, 100.0, 100.0,
           0.0, 0.0, 0.0, 15.0, 0.0, 95, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- 37013: Bladen-style single late vote (rej_postal_late=1, post_t0=1/441) -> hides by_t0/after_t0, keeps prefix
          (2024, '2024-11-05', '37013', 'BLADEN', 'domestic_mail',
           600.0, 580.0, 441.0, 21.0, 0.0, 0.0, 420.0, 21.0, 50.0, 50.0,
           1.0, 0.0, 0.0, 20.0, 0.0, 441, 0.684807, 0.907029, 0.943311, 0.997732, 0.002268, 4.0),
          -- 37015: hidden substituted=7 (hide_cure_sub) -> must also hide undeliverable/spoiled/outstanding
          (2024, '2024-11-05', '37015', 'BRUNSWICK', 'domestic_mail',
           500.0, 450.0, 300.0, 20.0, 0.0, 7.0, 280.0, 20.0, 50.0, 50.0,
           20.0, 0.0, 0.0, 0.0, 0.0, 300, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- 37017: small (t1, t0] interval (5/500) hides by_t0/after_t0 while keeping by_t7/t3/t1
          (2024, '2024-11-05', '37017', 'BUNCOMBE', 'domestic_mail',
           800.0, 700.0, 500.0, 30.0, 0.0, 0.0, 480.0, 20.0, 60.0, 60.0,
           20.0, 0.0, 0.0, 0.0, 0.0, 500, 0.60, 0.80, 0.95, 0.96, 0.04, 4.0),
          -- 37019: small (returned - accepted - rejected = 3) hides outcome triad
          (2024, '2024-11-05', '37019', 'BURKE', 'domestic_mail',
           500.0, 450.0, 200.0, 20.0, 0.0, 0.0, 180.0, 17.0, 60.0, 60.0,
           17.0, 0.0, 0.0, 0.0, 0.0, 200, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0),
          -- The same internally consistent row exposes attrition 5, unresolved flags 2
          -- and post-election arrivals minus late rejections 5.
          (2024, '2024-11-05', '37023', 'TEST', 'domestic_mail',
           100.0, 100.0, 80.0, 30.0, 13.0, 15.0, 65.0, 15.0, 2.0, 1.0,
           15.0, 0.0, 0.0, 0.0, 0.0, 80, 0.15, 0.30, 0.50, 0.75, 0.25, 4.0),
          -- Only the flagged - rejected gap is small (20 - 15 = 5).
          (2024, '2024-11-05', '37025', 'TEST', 'domestic_mail',
           100.0, 100.0, 80.0, 20.0, 0.0, 0.0, 65.0, 15.0, 0.0, 0.0,
           15.0, 0.0, 0.0, 0.0, 0.0, 80, 0.15, 0.30, 0.50, 0.75, 0.25, 4.0),
          -- 37021: small implied rej_other_admin = 20 - 15 = 5 (with raw rej_other_admin=0) hides all rej_* and by_t0/after_t0
          (2024, '2024-11-05', '37021', 'CABARRUS', 'domestic_mail',
           500.0, 450.0, 200.0, 20.0, 0.0, 0.0, 180.0, 20.0, 60.0, 60.0,
           15.0, 0.0, 0.0, 0.0, 0.0, 200, 0.2, 0.5, 0.8, 0.9, 0.1, 4.0)
        ) t(
          "Year", election_date, county_fips_2022, county_name, mail_channel,
          ballots_requested, ballots_sent, ballots_returned, ballots_flagged_defect,
          ballots_cured, ballots_substituted_in_person, ballots_accepted,
          ballots_rejected_total, ballots_undeliverable, ballots_spoiled_or_cancelled,
          rej_postal_late, rej_signature_mismatch, rej_signature_missing,
          rej_envelope_objective, rej_other_admin, returned_with_dates,
          share_arrived_by_t7, share_arrived_by_t3, share_arrived_by_t1,
          share_arrived_by_t0, share_arrived_post_eday, median_send_to_return_days
        );
        """
    )
    con.execute(f"CREATE TABLE mail_ballot_totals AS {_duck_sql('mail_ballot_totals')}")
    con.execute(
        f"CREATE TABLE mail_lifecycle_funnel_7state AS {_duck_sql('mail_lifecycle_funnel_7state')}"
    )
    rows = {
        r["county_fips_2022"]: r
        for r in con.sql("SELECT * FROM mail_lifecycle_funnel_7state").to_arrow_table().to_pylist()
    }
    # Contract k>=11 check passes with 0 violations and stage_4_returned is nullable.
    rule_sql = _sql_rule("mail_lifecycle_funnel_7state", "ballot_level_panel_k11_clean").replace(
        "${object}", "mail_lifecycle_funnel_7state"
    )
    assert con.execute(rule_sql).fetchone() == (0,)
    stage4_prop = next(
        p
        for p in _contract("mail_lifecycle_funnel_7state")["schema"][0]["properties"]
        if p["name"] == "stage_4_returned"
    )
    assert not stage4_prop.get("required")

    # The true zero stays visible. The flagged total would reveal 40 - 15 - 20 = 5.
    ok = rows["37001"]
    assert ok["stage_4_returned"] == 700
    assert ok["stage_5_flagged_defect"] is None
    assert ok["stage_6b_substituted_in_person"] == 0
    assert ok["rej_signature_mismatch"] == 0
    assert ok["attrition_unreturned_outstanding"] == 100

    review = rows["37023"]
    assert review["stage_4_returned"] == 80
    assert review["stage_7_counted"] == 65
    assert review["stage_8_rejected_total"] == 15
    for field in (
        "stage_6b_substituted_in_person",
        "stage_6_cured_or_substituted",
        "stage_5_flagged_defect",
        "cure_resolution_rate",
        "arrival_share_by_t0",
        "arrival_share_post_t0",
        "attrition_undeliverable",
        "attrition_spoiled_or_cancelled",
        "attrition_unreturned_outstanding",
    ):
        assert review[field] is None, field
    # 20 arrived after Election Day and 15 were rejected as late, which would reveal 5. The share by arrival is
    # withheld, so the late rejections can stay: nothing else shown says how many came after Election Day.
    assert review["rej_postal_late"] == 15
    assert review["arrival_share_by_t1"] == 0.5
    assert rows["37025"]["stage_5_flagged_defect"] is None

    # Check each subtraction independently on both disclosure classes.
    rule = _sql_rule("mail_lifecycle_funnel_7state", "ballot_level_panel_k11_clean")
    for kind, state in [("ballot_level_panel", "NC"), ("county_k11_aggregate", "NV")]:
        for mutation in (
            "15 AS stage_6b_substituted_in_person",
            "30 AS stage_5_flagged_defect, 13 AS stage_6a_cured_accepted",
            "20 AS stage_5_flagged_defect",
            "15 AS rej_postal_late, 0.25 AS arrival_share_post_t0",
            "15 AS rej_postal_late, 0.75 AS arrival_share_by_t0",
            "75 AS stage_7_counted",
        ):
            bad = f"""(SELECT * REPLACE ('{state}' AS "State_Abbr", '{kind}' AS source_granularity,
                    {mutation}) FROM mail_lifecycle_funnel_7state WHERE county_fips_2022='37023')"""
            assert con.execute(rule.replace("${object}", bad)).fetchone() == (1,), (kind, mutation)

    # 37003 & 37005 hide the outcome triad and derived shares together.
    for fips in ("37003", "37005"):
        r = rows[fips]
        assert r["stage_4_returned"] is None
        assert r["stage_7_counted"] is None
        assert r["stage_8_rejected_total"] is None
        assert r["rejection_rate_of_returned"] is None
        assert r["arrival_curve_n"] is None

    # 37007 hides all 5 rejection-reason columns while keeping rejected_total=22.
    r7 = rows["37007"]
    assert r7["stage_8_rejected_total"] == 22
    for col in (
        "rej_postal_late",
        "rej_signature_mismatch",
        "rej_signature_missing",
        "rej_envelope_objective",
        "rej_other_admin",
    ):
        assert r7[col] is None

    # 37009 hides all 3 attrition columns so outstanding is NOT recomputed by funnel SQL.
    r9 = rows["37009"]
    assert r9["attrition_undeliverable"] is None
    assert r9["attrition_spoiled_or_cancelled"] is None
    assert r9["attrition_unreturned_outstanding"] is None

    # 37011 hides the arrival curve and the returned ballots together when only 1 to 10 of them have no date.
    r11 = rows["37011"]
    assert r11["stage_4_returned"] is None
    assert r11["arrival_curve_n"] is None
    assert r11["arrival_share_by_t7"] is None
    assert r11["median_send_to_return_days"] is None

    # 37013 (Bladen-style single late vote): hides rej_* and by_t0/after_t0 while keeping safe prefix.
    r13 = rows["37013"]
    assert r13["rej_postal_late"] is None
    assert r13["arrival_share_by_t0"] is None
    assert r13["arrival_share_post_t0"] is None
    assert r13["arrival_share_by_t7"] == 0.684807
    assert r13["arrival_share_by_t3"] == 0.907029
    assert r13["arrival_share_by_t1"] == 0.943311

    # 37015 (hidden substituted=7): also hides undeliverable, spoiled, and outstanding.
    r15 = rows["37015"]
    assert r15["stage_6b_substituted_in_person"] is None
    assert r15["attrition_undeliverable"] is None
    assert r15["attrition_spoiled_or_cancelled"] is None
    assert r15["attrition_unreturned_outstanding"] is None

    # 37017 (small (t1, t0] interval = 5): hides by_t0/after_t0, preserves prefix where remainder >= 11.
    r17 = rows["37017"]
    assert r17["arrival_share_by_t1"] == 0.95
    assert r17["arrival_share_by_t0"] is None
    assert r17["arrival_share_post_t0"] is None

    # 37019 (small returned - accepted - rejected = 3): hides outcome triad.
    r19 = rows["37019"]
    assert r19["stage_4_returned"] is None
    assert r19["stage_7_counted"] is None
    assert r19["stage_8_rejected_total"] is None

    # 37021 (small implied rej_other_admin = 5): hides all rej_* and by_t0/after_t0.
    r21 = rows["37021"]
    assert r21["rej_postal_late"] is None
    assert r21["rej_other_admin"] is None
    assert r21["arrival_share_by_t0"] is None
    assert r21["arrival_share_post_t0"] is None


def test_ut_nvra_panel_cohorts_complementary_county_month_suppression() -> None:
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE ut_nvra_panel_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'UT', '49003', '2026-02-01', 'zero', 0, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          -- 2-cell county-month with 1 suppressed row -> both suppressed
          (2026, 'UT', '49003', '2026-02-01', 'voters_removed_private', 5, true, 'k11_suppressed', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49003', '2026-02-01', 'voters_removed_public', 16, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          -- 3-cell county-month with 1 suppressed row -> smallest visible sibling (b=20) suppressed too
          (2026, 'UT', '49005', '2026-03-01', 'a', 50, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49005', '2026-03-01', 'b', 20, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49005', '2026-03-01', 'c', 3, true, 'k11_suppressed', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          -- clean 2-cell county-month -> both remain visible
          (2026, 'UT', '49007', '2026-04-01', 'voters_removed_private', 30, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49007', '2026-04-01', 'voters_removed_public', 40, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          -- single-cell suppressed row -> stays suppressed
          (2026, 'UT', '49009', '2026-05-01', 'ALL_SUPPRESSED', 7, true, 'k11_suppressed', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          -- fail-closed when an upstream row omits k_suppressed on a [1, 10] count
          (2026, 'UT', '49011', '2026-06-01', 'voters_removed_private', 4, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49011', '2026-06-01', 'voters_removed_public', 25, false, 'none', 'dim', 'do_not_union_with_ut_nvra_monthly')
        ) t("Year", "State_Abbr", county_fips_2022, snapshot_date, removal_reason,
            panel_removal_records, k_suppressed, suppression_kind, panel_only_dimension, gold_overlap_guard);
        """
    )
    con.execute(f"CREATE TABLE ut_nvra_panel_cohorts AS {_duck_sql('ut_nvra_panel_cohorts')}")
    for rule_id in ("k11_suppressed_cells_null", "ut_no_single_suppressed_county_month"):
        rule_sql = _sql_rule("ut_nvra_panel_cohorts", rule_id).replace(
            "${object}", "ut_nvra_panel_cohorts"
        )
        assert con.execute(rule_sql).fetchall() == [(0,)], rule_id

    by_key = {
        (r["county_fips_2022"], r["removal_reason"]): (
            r["panel_removal_records"],
            r["k_suppressed"],
            r["suppression_kind"],
        )
        for r in con.sql("SELECT * FROM ut_nvra_panel_cohorts").to_arrow_table().to_pylist()
    }
    assert ("49003", "zero") not in by_key
    assert by_key[("49003", "voters_removed_private")] == (None, True, "k11_suppressed")
    assert by_key[("49003", "voters_removed_public")] == (None, True, "k11_suppressed")
    assert by_key[("49005", "a")] == (50, False, "none")
    assert by_key[("49005", "b")] == (None, True, "k11_suppressed")
    assert by_key[("49005", "c")] == (None, True, "k11_suppressed")
    assert by_key[("49007", "voters_removed_private")] == (30, False, "none")
    assert by_key[("49007", "voters_removed_public")] == (40, False, "none")
    assert by_key[("49009", "ALL_SUPPRESSED")] == (None, True, "k11_suppressed")
    assert by_key[("49011", "voters_removed_private")] == (None, True, "k11_suppressed")
    assert by_key[("49011", "voters_removed_public")] == (None, True, "k11_suppressed")


def test_survey_office_comments_2012_wi_ward_match_and_collision_guard() -> None:
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE MACRO regexp_like(text, pattern, flags := '') AS regexp_matches(text, pattern, flags)"
    )
    add_functions(con, "county_key", "survey_comment_key")
    con.execute(
        f"""
        CREATE TABLE survey_comment_topics AS
          SELECT * FROM read_csv('{ROOT / "answers" / "assets" / "survey_comment_topics.csv"}');
        CREATE TABLE dim_state AS SELECT 'WI' AS "State_Abbr", '55' AS state_fips;
        CREATE TABLE jurisdictions AS SELECT * FROM (VALUES
          (2012, 'WI', 'TOWN OF QUINCY - ADAMS COUNTY', '2012|WI|00100|TOWN OF QUINCY - ADAMS COUNTY|1', 'WI_00100', '55001'),
          (2012, 'WI', 'CITY OF MILWAUKEE - MULTIPLE COUNTIES', '2012|WI|00200|CITY OF MILWAUKEE - MULTIPLE COUNTIES|1', 'WI_00200', NULL),
          (2012, 'WI', 'TOWN OF DUP - ADAMS COUNTY', '2012|WI|00300|TOWN OF DUP - ADAMS COUNTY|1', 'WI_00300', '55001'),
          (2012, 'WI', 'TOWN OF DUP - ADAMS COUNTY', '2012|WI|00301|TOWN OF DUP - ADAMS COUNTY|1', 'WI_00301', '55001')
        ) t("Year", "State_Abbr", "Jurisdiction_Name", eavs_row_id, canonical_geo_id, county_fips_2022);
        CREATE TABLE survey_inconsistent_numbers (eavs_row_id VARCHAR, question VARCHAR);
        CREATE TABLE survey_unanswered_numbers (eavs_row_id VARCHAR, question VARCHAR);
        CREATE TABLE survey_changed_words ("Year" BIGINT, eavs_row_id VARCHAR, question VARCHAR, words VARCHAR, filed_on VARCHAR);
        CREATE TABLE survey_comments AS SELECT * FROM (VALUES
          (2012, '5500171370', 'A1', 'TOWN OF QUINCY - 01026 -  WARDS 1-3', 'Ward comment.'),
          (2012, '5507974908', 'A1', 'CITY OF MILWAUKEE - MAIN - 41251 -  WARD 125', 'Multi-county ward.'),
          (2012, '5500300100', 'A1', 'CITY OF ASHLAND - 02001 -  Ward 7', 'Colliding suffix.'),
          (2012, '5500179999', 'A1', 'TOWN OF DUP - 01999 -  Ward 1', 'Ambiguous town.')
        ) t("Year", survey_code, questions, office_name, comment);
        """
    )
    con.execute(f"CREATE TABLE survey_office_comments AS {_duck_sql('survey_office_comments')}")
    rows = {
        r[0]: r[1]
        for r in con.execute(
            "SELECT survey_code, eavs_row_id FROM survey_office_comments"
        ).fetchall()
    }
    assert rows["5500171370"] == "2012|WI|00100|TOWN OF QUINCY - ADAMS COUNTY|1"
    assert rows["5507974908"] == "2012|WI|00200|CITY OF MILWAUKEE - MULTIPLE COUNTIES|1"
    assert rows["5500300100"] is None
    assert rows["5500179999"] is None
    rule_sql = _sql_rule("survey_office_comments", "offices_are_found").replace(
        "${object}", "survey_office_comments"
    )
    assert "2012" not in rule_sql
    assert "WI" not in rule_sql


def test_state_errors_and_mart_1_flag_state_total_turnout_blank() -> None:
    con = duckdb.connect(":memory:")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        "CREATE MACRO mostly_zero(answers, zero_share, largest_whole) AS "
        "coalesce(answers >= 2 AND zero_share >= 0.95 AND largest_whole > 0, false)"
    )
    add_functions(con, "code", "share", "unless")
    con.execute(
        """
        CREATE TABLE known_errors (
          "Year" BIGINT, "State_Abbr" VARCHAR, is_statewide BOOLEAN, marks VARCHAR[]
        );
        CREATE TABLE corrections AS SELECT * FROM (VALUES
          (2024, 'AZ', 'state_total', 'blank', 'turnout_tot;turnout_ed;turnout_uocava;turnout_ev'),
          (2024, 'MO', 'state_total', 'blank', 'turnout_tot;turnout_ed')
        ) t("Year", "State_Abbr", level, action, columns);
        CREATE TABLE county_rows (
          "Year" BIGINT, "State_Abbr" VARCHAR, workers_are_minimum BOOLEAN,
          pollplace_ed_tot DOUBLE, turnout_ed DOUBLE, turnout_tot DOUBLE,
          mail_rej_tot DOUBLE, mail_ret DOUBLE, remov_tot DOUBLE, regist_tot DOUBLE,
          confnotc_tot DOUBLE, pworker_tot DOUBLE
        );
        """
    )
    con.execute(f"CREATE TABLE state_errors AS {_duck_sql('state_errors')}")
    con.execute(
        """
        CREATE TABLE state_totals AS SELECT * FROM (VALUES
          (2024, 'VT', 1, 1, 10000, 12000, 11000, 1.0, 1.0, false, false, false, 14000, 0.86, 0.83, 1.0, 0.71, 1.0, 0.79, true),
          (2024, 'AZ', 15, 15, NULL::DOUBLE, 5000000.0, 4500000.0, 1.0, 1.0, false, false, false, 5200000.0, 0.96, NULL::DOUBLE, 1.0, NULL::DOUBLE, 1.0, 0.87, true),
          (2024, 'MO', 115, 115, NULL::DOUBLE, 4300000.0, 4000000.0, 1.0, 1.0, false, false, false, 4500000.0, 0.95, NULL::DOUBLE, 1.0, NULL::DOUBLE, 1.0, 0.89, true),
          (2024, 'CO', 64, 64, 3200000.0, 4000000.0, 3800000.0, 1.0, 1.0, false, false, false, 4200000.0, 0.95, 0.8, 1.0, 0.76, 1.0, 0.90, true),
          (2014, 'MS', 82, 82, NULL::DOUBLE, 1800000.0, 1700000.0, 1.0, 0.75, false, false, false, 2000000.0, 0.9, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, NULL::DOUBLE, 0.85, false)
        ) t("Year", "State_Abbr", jurisdictions, counties, turnout_tot, regist_tot, regist_actv,
            regist_coverage, turnout_coverage, is_turnout_all_zero, is_regist_all_zero, is_overseas_wrong,
            cvap_est, registration_rate, turnout_rate, turnout_rate_coverage_share,
            turnout_rate_cvap, turnout_rate_cvap_coverage_share, active_registration_rate, has_state_rates);
        CREATE TABLE uf_vep ("Year" INT, "State_Abbr" VARCHAR, vep DOUBLE, vap DOUBLE, total_ballots_counted DOUBLE, highest_office_votes DOUBLE, vep_turnout_rate DOUBLE, vap_turnout_rate DOUBLE, ineligible_felons_total DOUBLE);
        CREATE TABLE mit_epi ("Year" INT, "State_Abbr" VARCHAR, epi_index DOUBLE, epi_release_year INT);
        CREATE TABLE fec_president ("Year" INT, "State_Abbr" VARCHAR, fec_pres_total_votes DOUBLE, margin_pct DOUBLE);
        CREATE TABLE fec_congress ("Year" INT, "State_Abbr" VARCHAR, fec_senate_total_votes DOUBLE, fec_house_total_votes DOUBLE, fec_highest_office_votes DOUBLE);
        CREATE TABLE medsl_state_votes ("Year" INT, "State_Abbr" VARCHAR, president_votes DOUBLE, president_blank DOUBLE, president_blank_rate DOUBLE, president_margin DOUBLE, senate_votes DOUBLE, senate_blank DOUBLE, senate_blank_rate DOUBLE);
        CREATE TABLE medsl_county_votes ("Year" INT, "State_Abbr" VARCHAR, matched BIGINT, votes DOUBLE);
        CREATE TABLE felony_disenfranchisement ("Year" INT, "State_Abbr" VARCHAR, total DOUBLE, total_pct DOUBLE, category VARCHAR, black DOUBLE, latino DOUBLE);
        CREATE TABLE overseas_survey ("Year" INT, place VARCHAR, sheet VARCHAR, series VARCHAR, records BIGINT, is_voter_survey BOOLEAN);
        CREATE TABLE state_survey_ratios ("Year" INT, "State_Abbr" VARCHAR, uocava_return_rate DOUBLE, uocava_count_rate DOUBLE, uocava_rejection_rate DOUBLE, uocava_late_rejection_share DOUBLE, uocava_signature_rejection_share DOUBLE, fpca_rejection_rate DOUBLE, uocava_rate_exceeds_one_flag BOOLEAN, sdr_share_of_turnout DOUBLE, sdr_election_day_share DOUBLE, sdr_non_election_day_share DOUBLE, sdr_rate_exceeds_one_flag BOOLEAN);
        CREATE TABLE state_survey_counts ("Year" INT, "State_Abbr" VARCHAR, trans_tot_clean DOUBLE, retrn_tot_clean DOUBLE, count_tot_clean DOUBLE, rej_tot_clean DOUBLE, uocava_structural_quarantine_flag BOOLEAN, uocava_cross_item_anomaly_count BIGINT, sdr_tot DOUBLE);
        INSERT INTO state_survey_counts ("Year", "State_Abbr", sdr_tot) VALUES (2024, 'VT', 5531);
        INSERT INTO state_survey_ratios ("Year", "State_Abbr", sdr_election_day_share, sdr_rate_exceeds_one_flag)
          VALUES (2024, 'VT', 1.00018079913, true), (2024, 'CO', 1.0, false);
        """
    )
    con.execute(
        f"CREATE TABLE mart_1_turnout_residual_votes AS {_duck_sql('mart_1_turnout_residual_votes')}"
    )
    rule_sql = _sql_rule(
        "mart_1_turnout_residual_votes", "mart1-missing-turnout-no-full-coverage"
    ).replace("${object}", "mart_1_turnout_residual_votes")
    assert con.execute(rule_sql).fetchall() == [(0,)]

    by_state = {
        r["State_Abbr"]: r
        for r in con.sql("SELECT * FROM mart_1_turnout_residual_votes").to_arrow_table().to_pylist()
    }
    assert by_state["VT"]["eavs_sdr_election_day_share"] is None
    assert by_state["VT"]["eavs_sdr_tot"] == 5531
    assert by_state["VT"]["eavs_sdr_rate_exceeds_one_flag"] is True
    assert by_state["CO"]["eavs_sdr_election_day_share"] == 1
    flags = _sql_rule("mart_1_turnout_residual_votes", "mart1-uocava-sdr-flags-null-honest")
    assert con.execute(flags.replace("${object}", "mart_1_turnout_residual_votes")).fetchone() == (
        0,
    )
    for st in ("AZ", "MO"):
        assert by_state[st]["has_upstream_errata_flag"] is True
        assert by_state[st]["eavs_turnout_jurisdiction_coverage_share"] is None
        assert by_state[st]["eavs_turnout_rate_coverage_share"] is None
        assert by_state[st]["eavs_turnout_rate_cvap_coverage_share"] is None
    assert by_state["CO"]["has_upstream_errata_flag"] is False
    assert by_state["CO"]["eavs_turnout_jurisdiction_coverage_share"] == 1.0
    assert by_state["CO"]["eavs_turnout_rate_coverage_share"] == 1.0
    assert by_state["MS"]["has_upstream_errata_flag"] is False
    assert by_state["MS"]["eavs_turnout_jurisdiction_coverage_share"] == 0.75


def test_dim_vcu_jurisdiction_fips_10_digit_parity_with_town_offices() -> None:
    con = duckdb.connect(":memory:")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern, flags := '') AS "
        "CASE WHEN flags = '' THEN list_value(regexp_extract(text, pattern, 1)) "
        "ELSE list_value(regexp_extract(text, pattern, 1, flags)) END"
    )
    add_functions(con, "code", "place_key", "place_name", "reported", "unless")
    add_functions(con, "vcu_admin_grain", "office_fips")
    con.execute(
        """
        CREATE TABLE census_places AS SELECT * FROM (VALUES
          ('33011', 'Hillsborough County', 'HILLSBOROUGH'), ('3301145140', 'Manchester city', 'MANCHESTER'),
          ('2303165725', 'Sanford city', 'SANFORD'), ('5002303175', 'Barre city', 'BARRE'), ('5002303250', 'Barre town', 'BARRE'))
          c(place_id, place_name, place_key);
        CREATE TABLE jurisdictions AS SELECT * FROM (VALUES
          (2004, 'ME', '2004|ME|2302913610|CODYVILLE PLT|1', '2302913610', NULL::VARCHAR, 'CODYVILLE PLT', '23029', '23029', 'municipality_single_county', NULL::VARCHAR, 100.0),
          (2004, 'NH', '2004|NH|3301145140|MANCHESTER 00|1', '3301145140', NULL::VARCHAR, 'MANCHESTER 00', '33011', '33011', 'municipality_single_county', NULL::VARCHAR, 5000.0),
          (2012, 'NH', '2012|NH|3300705141|BERLIN 01|1', '3300705141', NULL::VARCHAR, 'BERLIN 01', '33007', '33007', 'municipality_single_county', NULL::VARCHAR, 200.0)
        ) t("Year", "State_Abbr", eavs_row_id, canonical_geo_id, "FIPSCode", "Jurisdiction_Name",
            county_fips_2022, county_fips_2020, geo_resolution, wrong_row, regist_tot);
        CREATE TABLE ct_towns (legacy_cousub_fips VARCHAR, town_name VARCHAR, planning_region_fips VARCHAR);
        CREATE TABLE mi_spending (place_id VARCHAR, place_name VARCHAR, county_fips_2022 VARCHAR, place_type VARCHAR);
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('ME', '23'), ('NH', '33')) t("State_Abbr", state_fips);
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES ('23029'), ('33011'), ('33007')) t(county_fips_2022);
        """
    )
    con.execute("""
        INSERT INTO dim_state VALUES ('WI', '55'), ('MI', '26'), ('CT', '09'), ('VT', '50');
        INSERT INTO jurisdictions ("Year","State_Abbr",eavs_row_id,canonical_geo_id,"FIPSCode","Jurisdiction_Name",
                                  county_fips_2020,geo_resolution) VALUES
          (2024,'ME','d','2303165760','2303165760','SANFORD','23031','municipality_single_county'),
          (2024,'VT','e','5002399999','5002399999','BARRE','50023','municipality_single_county'),
          (2024,'VT','f','5000724400','5000724400','ESSEX JUNCTION','50007','municipality_single_county');
        INSERT INTO mi_spending VALUES ('1', 'Town', '26001', 'town');
        INSERT INTO jurisdictions ("Year","State_Abbr",eavs_row_id,canonical_geo_id,
                                  "FIPSCode","Jurisdiction_Name",geo_resolution) VALUES
          (2004,'WI','a','WI_09175','09175','Town A','municipality_single_county'),
          (2004,'ME','b','ME_OVERSEAS','23','Overseas','statewide'),
          (2004,'CT','c','CT_TOWN','0900100001','Town C','municipality_single_county');
    """)
    con.execute(
        f"CREATE TABLE dim_vcu_jurisdiction AS {_duck_sql('dim_vcu_jurisdiction').replace('first_value(', 'first(')}"
    )
    unmatched = con.execute(
        """
        SELECT count(*)
        FROM (VALUES ('2302913610'), ('3301145140'), ('3300705141')) t(fips_10_digit)
        LEFT JOIN dim_vcu_jurisdiction d ON d.fips_10_digit = t.fips_10_digit
        WHERE d.fips_10_digit IS NULL
        """
    ).fetchone()
    assert unmatched == (0,)
    assert con.execute("""
        SELECT canonical_geo_id, fips_10_digit, reporting_years_csv FROM dim_vcu_jurisdiction
        WHERE canonical_geo_id IN ('CT_TOWN','WI_09175','ME_OVERSEAS','MI_COA_MI-1')
        ORDER BY canonical_geo_id
    """).fetchall() == [
        ("CT_TOWN", "0900100001", "2004"),
        ("ME_OVERSEAS", None, "2004"),
        ("MI_COA_MI-1", None, None),
        ("WI_09175", None, "2004"),
    ]
    # Sanford is found by its name, since the survey has an old code. Two places are called Barre, so the name doesn't say.
    assert con.execute("""
        SELECT "Jurisdiction_Name", vcu_admin_grain FROM dim_vcu_jurisdiction
        WHERE "State_Abbr" IN ('ME', 'NH', 'VT') AND geo_resolution <> 'statewide' ORDER BY 1
    """).fetchall() == [
        ("BARRE", "town"),
        ("BERLIN 01", "ward"),
        ("CODYVILLE PLT", "plantation"),
        ("ESSEX JUNCTION", "city"),
        ("MANCHESTER 00", "city"),
        ("SANFORD", "city"),
    ]


def test_dim_vcu_jurisdiction_census_grain_edge_cases_and_wi_strip() -> None:
    con = duckdb.connect(":memory:")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        "CREATE MACRO regexp_match(text, pattern, flags := '') AS "
        "CASE WHEN flags = '' THEN list_value(regexp_extract(text, pattern, 1)) "
        "ELSE list_value(regexp_extract(text, pattern, 1, flags)) END"
    )
    add_functions(con, "code", "place_key", "place_name", "reported", "unless")
    add_functions(con, "vcu_admin_grain", "office_fips")
    con.execute(
        """
        CREATE TABLE census_places AS SELECT * FROM (VALUES
          ('2501501360', 'Amherst Town city', 'AMHERST'),
          ('3301726020', 'Farmington town', 'FARMINGTON'),
          ('3300704000', 'Beans purchase', 'BEANS'),
          ('2300911930', 'Central Hancock UT', 'CENTRALHANCOCKUT'),
          ('2302956700', 'Passamaquoddy Indian Township Reservation', 'PASSAMAQUODDYINDIANRESERVATION'),
          ('2302959650', 'Passamaquoddy Pleasant Point Reservation', 'PASSAMAQUODDYPLEASANTPOINTRESERVATION'),
          ('5511572925', 'Shawano city', 'SHAWANO')
        ) c(place_id, place_name, place_key);
        CREATE TABLE jurisdictions AS SELECT * FROM (VALUES
          (2024, 'MA', '2024|MA|2501501325|AMHERST TOWN|1', '2501501325', '2501501325', 'AMHERST TOWN', '25015', '25015', 'municipality_single_county'),
          (2012, 'NH', '2012|NH|3301726020|FARMINGTON 00|1', '3301726020', '3301726020', 'FARMINGTON 00', '33017', '33017', 'municipality_single_county'),
          (2024, 'NH', '2024|NH|3301726020|FARMINGTON 01|1', '3301726020', '3301726020', 'FARMINGTON 01', '33017', '33017', 'municipality_single_county'),
          (2024, 'NH', '2024|NH|3301145141|MANCHESTER 01|1', '3301145141', '3301145141', 'MANCHESTER 01', '33011', '33011', 'municipality_single_county'),
          (2024, 'NH', '2024|NH|3300704000|BEAN''S PURCHASE 00|1', '3300704000', '3300704000', 'BEAN''S PURCHASE 00', '33007', '33007', 'municipality_single_county'),
          (2024, 'ME', '2024|ME|2300911930|CENTRAL HANCOCK UT|1', '2300911930', '2300911930', 'CENTRAL HANCOCK UT', '23009', '23009', 'municipality_single_county'),
          (2024, 'ME', '2024|ME|2302956700|PASSAMAQUODDY INDIANSHIP RESERVATI|1', '2302956700', '2302956700', 'PASSAMAQUODDY INDIANSHIP RESERVATI', '23029', '23029', 'municipality_single_county'),
          (2024, 'ME', '2024|ME|2302959650|PLEASANT POINT VOTING D|1', '2302959650', '2302959650', 'PLEASANT POINT VOTING D', '23029', '23029', 'municipality_single_county'),
          (2024, 'WI', '2024|WI|WI_55115_GRANT|TOWN OF GRANT - SHAWANO COUNTY|1', 'WI_55115_GRANT', NULL::VARCHAR, 'TOWN OF GRANT - SHAWANO COUNTY', '55115', '55115', 'municipality_single_county'),
          (2024, 'WI', '2024|WI|WI_55115_GRANT_BARE|GRANT - SHAWANO COUNTY|1', 'WI_55115_GRANT_BARE', NULL::VARCHAR, 'GRANT - SHAWANO COUNTY', '55115', '55115', 'municipality_single_county')
        ) t("Year", "State_Abbr", eavs_row_id, canonical_geo_id, "FIPSCode", "Jurisdiction_Name",
            county_fips_2022, county_fips_2020, geo_resolution);
        CREATE TABLE ct_towns (legacy_cousub_fips VARCHAR, town_name VARCHAR, planning_region_fips VARCHAR);
        CREATE TABLE mi_spending (place_id VARCHAR, place_name VARCHAR, county_fips_2022 VARCHAR, place_type VARCHAR);
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('MA', '25'), ('ME', '23'), ('NH', '33'), ('WI', '55')) t("State_Abbr", state_fips);
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES ('25015'), ('33017'), ('33011'), ('33007'), ('23009'), ('23029'), ('55115')) t(county_fips_2022);
        """
    )
    con.execute(
        f"CREATE TABLE dim_vcu_jurisdiction AS {_duck_sql('dim_vcu_jurisdiction').replace('first_value(', 'first(')}"
    )
    got = dict(
        con.execute("SELECT canonical_geo_id, vcu_admin_grain FROM dim_vcu_jurisdiction").fetchall()
    )
    assert got == {
        "2501501325": "city",
        "3301726020": "town",
        "3301145141": "ward",
        "3300704000": "unincorporated_place",
        "2300911930": "unincorporated_place",
        "2302956700": "reservation",
        "2302959650": "voting_district",
        "WI_55115_GRANT": "town",
        # Negative control: stripping " - SHAWANO COUNTY" prevents mis-join to Shawano city.
        "WI_55115_GRANT_BARE": "town",
    }


def test_county_totals_normalizes_sd_46113_to_46102() -> None:
    con = duckdb.connect(":memory:")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    add_functions(
        con,
        "few_answered",
        "material_blank",
        "partly_reported",
        "provisional_outcomes",
        "unless",
        "weight",
    )
    ts_props = json.loads((ROOT / "sources" / "timeseries.json").read_text("utf-8"))["schema"][0][
        "properties"
    ]
    ts_num_cols = [
        p["name"]
        for p in ts_props
        if p.get("logicalType") in ("number", "integer")
        and p["name"]
        not in (
            "Year",
            "prov_tot",
            "prov_countfull",
            "prov_countpart",
            "prov_rej",
            "prov_oth",
            "regist_tot",
        )
    ]
    extra_cols = ", ".join(f'NULL::DOUBLE AS "{c}"' for c in ts_num_cols)
    con.execute(
        f"""
        CREATE TABLE ct_county_shares (county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, counties BIGINT);
        CREATE TABLE jurisdictions AS SELECT 2004 AS "Year", 'SD' AS "State_Abbr", '46102' AS county_fips_2022, 100.0 AS regist_tot;
        CREATE TABLE split_cities (county_fips_2022 VARCHAR, total_is_off BOOLEAN);
        CREATE TABLE county_errors ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, any_error BOOLEAN);
        CREATE TABLE state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, any_error BOOLEAN);
        CREATE TABLE county_rows AS SELECT
          2004 AS "Year", 'SD' AS "State_Abbr", '46102' AS county_fips_2022, '46113' AS county_fips_2020,
          'county' AS geo_resolution, false AS has_town_code, false AS any_error,
          100.0 AS regist_tot_filed, false AS registration_error, 100.0 AS voters, NULL::VARCHAR AS wrong_answer,
          10.0 AS prov_tot, 8.0 AS prov_countfull, 0.0 AS prov_countpart, 2.0 AS prov_rej, 0.0 AS prov_oth,
          100.0 AS regist_tot, {extra_cols};
        """
    )
    con.execute(
        f"CREATE TABLE county_totals AS {_duck_sql('county_totals').replace('make_array(', 'list_value(')}"
    )
    assert con.execute(
        "SELECT county_fips_2022, county_fips_2020 FROM county_totals"
    ).fetchall() == [("46102", "46102")]


def test_county_election_budgets_harmonized_clamps_ny_float_drift() -> None:
    con = duckdb.connect(":memory:")
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    add_functions(
        con, "budget_rank", "budget_tier", "code", "few_answered", "material_blank", "unless"
    )
    con.execute(
        """
        CREATE TABLE mohr_general_finance ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, jurisdiction_type VARCHAR, jurisdiction_name VARCHAR, total_expenditure DOUBLE);
        CREATE TABLE mohr_mit_opcap ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, county VARCHAR, total DOUBLE, operating_total DOUBLE, capital_total DOUBLE, elect_op DOUBLE, elect_const DOUBLE, elect_fixed DOUBLE, personal_services DOUBLE, operating_expenditure DOUBLE, capital_outlay DOUBLE, debt_service DOUBLE, salaries_and_wages DOUBLE, employee_benefits DOUBLE, services_and_supplies DOUBLE, capital_outlay_b DOUBLE, salaries DOUBLE, operating DOUBLE, county_clerk_election_no_breakdown DOUBLE);
        CREATE TABLE ca_sco ("Year" BIGINT, fiscal_year BIGINT, county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, county_name VARCHAR, total_election_expenditure DOUBLE, general_fund_expenditure DOUBLE, special_revenue_expenditure DOUBLE, capital_projects_expenditure DOUBLE, debt_service_expenditure DOUBLE, permanent_fund_expenditure DOUBLE);
        CREATE TABLE general_government_spending ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, place_type VARCHAR, spending DOUBLE);
        CREATE TABLE state_audit_budgets AS SELECT * FROM (VALUES
          (2012, 2012, 'NY', '36105', '36105', 'ny_osc_st3', 'election_only', 'county_gov_full_authority', 'county_general', 1000000.00, 1000000.00, 0.00, true, NULL::VARCHAR),
          (2013, 2013, 'NY', '36105', '36105', 'ny_osc_st3', 'election_only', 'county_gov_full_authority', 'county_general', 1000000.00, 1000000.00, 0.00, true, NULL::VARCHAR),
          (2014, 2014, 'NY', '36105', '36105', 'ny_osc_st3', 'election_only', 'county_gov_full_authority', 'county_general', 1000000.00, 1000000.00, 0.00, true, NULL::VARCHAR),
          (2015, 2015, 'NY', '36105', '36105', 'ny_osc_st3', 'election_only', 'county_gov_full_authority', 'county_general', 1000000.00, 1000000.00, 7.275958e-12, true, NULL::VARCHAR)
        ) t("Year", fiscal_year, "State_Abbr", county_fips_2022, county_fips_2020, source_system,
            coa_scope_grade, tier, revenue_source, total, operating, capital, adds_up, flag);
        CREATE TABLE ct_county_shares (county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, counties BIGINT);
        CREATE TABLE dim_county_2022 AS SELECT '36105' AS county_fips_2022, 'Sullivan County' AS county_name;
        CREATE TABLE county_rows ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, regist_tot_jump_flag BOOLEAN, voters DOUBLE, regist_actv DOUBLE, turnout_tot DOUBLE, wrong_answer VARCHAR);
        CREATE TABLE state_errors ("Year" BIGINT, "State_Abbr" VARCHAR, turnout_error BOOLEAN);
        CREATE TABLE county_errors ("Year" BIGINT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, registration_error BOOLEAN, turnout_error BOOLEAN);
        CREATE TABLE county_finances ("Year" BIGINT, county_fips_2022 VARCHAR, alfin_code89_general_gov_usd DOUBLE, alfin_total_direct_exp_usd DOUBLE, alfin_survey_kind VARCHAR, alfin_has_county_gov BOOLEAN, alfin_unit_scope VARCHAR);
        """
    )
    budget_sql = _duck_sql("county_election_budgets_harmonized")
    con.execute(f"CREATE TABLE budgets AS {budget_sql}")
    (cap4,) = con.execute(
        'SELECT cycle4_capital_spend_usd FROM budgets WHERE "Year" = 2015'
    ).fetchone()
    assert cap4 == 0.0
    assert math.copysign(1.0, cap4) > 0
    # Verify negative sliding-window IEEE-754 drift (-1.455192e-11) also clamps to +0.0.
    cycles_expr = budget_sql[
        budget_sql.index(", cycles AS (") + 2 : budget_sql.index('\nSELECT c."Year"')
    ]
    residuals = con.execute(
        f"""
        WITH windows AS (
          SELECT 4 AS years, 0.0 AS total_4, 4 AS operating_years, 0.0 AS operating_4,
                 4 AS capital_years, amount::DOUBLE AS capital_4, false AS is_excluded
          FROM (VALUES (-1.455192e-11), (-1e-9), (-1e-7), (-3836.0)) t(amount)
        ), {cycles_expr}
        SELECT capital_4 FROM cycles ORDER BY capital_4 DESC
        """
    ).fetchall()
    assert residuals == [(0.0,), (-1e-9,), (-1e-7,), (-3836.0,)]
    assert math.copysign(1.0, residuals[0][0]) > 0


def test_catalog_refspec_county_succession_link_and_state_count_copy_honesty() -> None:
    catalog = json.loads((ROOT / "catalog.json").read_text("utf-8"))
    ref_links = catalog["peers"]["refspec"]["links"]
    succ_links = [
        item
        for item in ref_links
        if item["table"] == "bridge_county_2020_2022" and item["to"] == "county-succession"
    ]
    assert succ_links == [
        {
            "table": "bridge_county_2020_2022",
            "column": "county_fips_2020",
            "to": "county-succession",
            "to_column": "county_fips",
            "cardinality": "many_to_one",
            "meaning": (
                "The Census county-boundary succession history in RefSpec for counties that "
                "split, merged, or changed FIPS codes. Unchanged counties have no match."
            ),
        }
    ]
    descriptor = {
        "project_id": "urn:eavs-clc:project",
        "tables": [
            {"contract_object": "bridge_county_2020_2022", "table_name": "bridge-county-2020-2022"}
        ],
        "relationships": [],
    }
    catalog_links.add_peer_links(
        descriptor,
        {"refspec": {"links": succ_links}},
        {"refspec": {"id": "urn:refspec:catalog:public"}},
    )
    assert descriptor["relationships"][0]["id"] == (
        "urn:eavs-clc:relationship:bridge-county-2020-2022-to-refspec-county-succession-county-fips-2020"
    )

    wording = json.loads((ROOT / "wording.json").read_text("utf-8"))
    for needle in ("38 U.S. states", "38 states", "22 U.S. states", "22 states", "42 U.S. states"):
        assert needle not in json.dumps(catalog["added"]), needle
        assert needle not in json.dumps(wording), needle
    for name, expected in (
        ("cvr_county_forensics_summary", "35 U.S. states"),
        ("cvr_county_ballot_method_summary", "35 U.S. states"),
        ("enr_ballot_mode_county_summary", "20 states"),
        ("silver_election_data_coverage", "41 U.S. states"),
    ):
        lims = _contract(name)["description"]["limitations"]
        assert expected in lims, (name, lims)
        assert "D.C." not in lims, (name, lims)


def test_nc_mail_funnel_blocks_each_seat9_difference_and_keeps_eleven() -> None:
    """Both differences are five in the first row. Each must also fail on its own."""
    con = duckdb.connect(":memory:")
    _setup_empty_mail_sources(con)
    con.execute("""
        CREATE TABLE north_carolina_mail_ballots AS
        SELECT 2024 AS "Year", '2024-11-05' AS election_date, fips AS county_fips_2022,
               'TEST' AS county_name, 'domestic_mail' AS mail_channel,
               issued AS ballots_requested, issued AS ballots_sent, 120 AS ballots_returned,
               cured + 13 AS ballots_flagged_defect, cured AS ballots_cured,
               15 AS ballots_substituted_in_person, 107 AS ballots_accepted,
               13 AS ballots_rejected_total, 0 AS ballots_undeliverable,
               0 AS ballots_spoiled_or_cancelled, 0 AS rej_postal_late,
               0 AS rej_signature_mismatch, 0 AS rej_signature_missing,
               0 AS rej_envelope_objective, 13 AS rej_other_admin,
               120 AS returned_with_dates, 1.0 AS share_arrived_by_t7,
               1.0 AS share_arrived_by_t3, 1.0 AS share_arrived_by_t1,
               1.0 AS share_arrived_by_t0, 0.0 AS share_arrived_post_eday,
               14.0 AS median_send_to_return_days
        FROM (VALUES ('37001',140,102), ('37003',140,96),
                     ('37005',146,102), ('37007',146,96)) src(fips,issued,cured)
    """)
    con.execute(f"CREATE TABLE mail_ballot_totals AS {_duck_sql('mail_ballot_totals')}")
    con.execute(f"CREATE TABLE funnel AS {_duck_sql('mail_lifecycle_funnel_7state')}")
    rule = _sql_rule("mail_lifecycle_funnel_7state", "ballot_level_panel_k11_clean")
    assert con.sql(rule.replace("${object}", "funnel")).fetchall() == [(0,)]
    assert con.sql("""
        SELECT county_fips_2022, stage_6a_cured_accepted, stage_6b_substituted_in_person,
               stage_6_cured_or_substituted, stage_5_flagged_defect, attrition_unreturned_outstanding
        FROM funnel ORDER BY 1
    """).fetchall() == [
        ("37001", None, None, None, None, None),
        ("37003", None, None, None, None, None),
        ("37005", None, None, None, None, None),
        ("37007", 96, 15, 111, 109, 11),
    ]
    for issued, cured, violations in [(140, 102, 1), (140, 96, 1), (146, 102, 1), (146, 96, 0)]:
        exposed = f"""(SELECT * REPLACE (
            {issued} AS stage_1_requested, {issued} AS stage_2_issued, {issued} AS stage_3_mailed,
            {cured} AS stage_6a_cured_accepted, {cured}+13 AS stage_5_flagged_defect,
            {cured}+15 AS stage_6_cured_or_substituted, NULL AS attrition_unreturned_outstanding)
            FROM funnel WHERE county_fips_2022='37007')"""
        assert con.sql(rule.replace("${object}", exposed)).fetchall() == [(violations,)]
