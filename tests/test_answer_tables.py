"""Answer tables that add up rows a publisher lists more than once."""

import duckdb

import answers


def test_rhode_island_batches_counted_together_are_counted_once():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE ri_rla_batches AS SELECT * FROM (VALUES
          (2024, 'MB Pawtucket 1', 'MB Pawtucket 1&2', 650.0),
          (2024, 'MB Pawtucket 2', 'MB Pawtucket 1&2', 614.0),
          (2024, 'MB Pawtucket 1&2', 'Combines MB Pawtucket 1, MB Pawtucket 2', 1264.0),
          (2024, 'Pawtucket 2801', NULL, 605.0),
          (2026, 'Smithfield 3106 (combined)', 'Combines Smithfield 3106 - 1', 679.0)
        ) b("Year", batch_name, combined_batch, ballots_in_batch)
    """)
    query = (answers.ROOT / "answers" / "tables" / "rhode_island_audits.sql").read_text()
    con.execute(f"CREATE TABLE audits AS {query}")
    assert con.sql("SELECT batch_name FROM audits WHERE is_sum").fetchall() == [
        ("MB Pawtucket 1&2",)
    ]
    counted = 'SELECT sum(ballots_in_batch) FROM audits WHERE NOT is_sum GROUP BY "Year" ORDER BY 1'
    assert con.sql(counted).fetchall() == [(679.0,), (1869.0,)]


def test_a_zero_that_a_whole_state_shares_is_no_answer():
    sql = (answers.ROOT / "answers" / "tables" / "jurisdictions.sql").read_text()
    asked = sql[sql.index("asked AS (") : sql.index("), answered AS (")]
    names = ("regist_tot", "turnout_tot", "remov_tot", "remov_moved", "remov_convic")
    names += ("remov_death", "remov_novote", "confnotc_tot", "mail_trans_tot", "mail_ret")
    names += ("pworker_tot", "removed_most", "regist_actv", "mail_count", "mail_rej_tot")
    names += ("turnout_ed", "turnout_ev", "turnout_mail", "turnout_allmail", "rejected_most")
    names += ("mail_rej_late", "mail_rej_novotersign", "mail_rej_nomatchsign", "pworker_ed")
    names += ("prov_tot", "prov_rej", "provisional_most")
    con = duckdb.connect()
    con.execute("CREATE MACRO unless(wrong, value) AS CASE WHEN wrong THEN NULL ELSE value END")
    # Alabama's six counties all say 0. Two in Alaska don't. Arizona has too few to tell. Oregon mails
    # every voter a ballot, so nobody voting on Election Day is true there. South Dakota has early voters.
    con.execute(f"""CREATE TABLE placed AS
        SELECT 2024 AS "Year", state AS "State_Abbr", number, number = 5 AS reasons_above_total,
          state = 'OR' AS workers_are_minimum, {", ".join(f"0 AS {n}" for n in names)}
        FROM (VALUES ('AL', 6), ('AK', 6), ('AZ', 5), ('OR', 6), ('SD', 6)) s(state, size), range(6) n(number)
        WHERE number < size;
        UPDATE placed SET turnout_tot = 50 WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET remov_moved = 9, removed_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET mail_rej_late = 9, rejected_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET turnout_tot = 50, turnout_allmail = 50 WHERE "State_Abbr" = 'OR';
        UPDATE placed SET prov_rej = 9, provisional_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 1;
        UPDATE placed SET pworker_tot = 4 WHERE "State_Abbr" IN ('AK', 'OR')""")
    found = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_tot), count(remov_moved),
        count(remov_novote), count(remov_death), count(*) FILTER (WHERE filed_no_ballots)
        FROM asked WHERE "State_Abbr" < 'OR' GROUP BY 1 ORDER BY 1""").fetchall()
    # No removals for not voting can be true of a whole state, when it gave other reasons. No deaths can't.
    # The reasons of the sixth county add up to more than its removals.
    assert found == [("AK", 6, 5, 5, 0, 4), ("AL", 0, 0, 0, 0, 6), ("AZ", 5, 5, 5, 5, 5)]
    # The same goes for the reasons that mail ballots were turned away.
    reasons = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(mail_rej_late),
        count(mail_rej_nomatchsign) FROM asked WHERE "State_Abbr" < 'AZ' GROUP BY 1 ORDER BY 1""")
    assert reasons.fetchall() == [("AK", 6, 6), ("AL", 0, 0)]
    # Nobody in Alabama had a provisional ballot, which only Minnesota, North Dakota and New Hampshire allow.
    # Oregon filed 4 poll workers for each precinct.
    counts = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(prov_tot), count(prov_rej),
        count(pworker_tot) FROM asked WHERE "State_Abbr" IN ('AK', 'AL', 'OR') GROUP BY 1 ORDER BY 1""")
    assert counts.fetchall() == [("AK", 6, 6, 6), ("AL", 0, 0, 0), ("OR", 0, 0, 0)]
    ways = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_ed), count(turnout_ev),
        count(turnout_mail), count(mail_count) FROM asked GROUP BY 1 ORDER BY 1""").fetchall()
    assert ways == [
        ("AK", 0, 6, 0, 0),
        ("AL", 0, 6, 0, 0),
        ("AZ", 5, 5, 5, 5),
        ("OR", 6, 6, 6, 0),
        ("SD", 0, 0, 0, 0),
    ]


def test_poll_workers_that_follow_a_formula_are_no_count():
    sql = (answers.ROOT / "answers" / "tables" / "jurisdictions.sql").read_text()
    minimums = sql[sql.index("WITH worker_ratios AS (") : sql.index("), placed AS (")]
    con = duckdb.connect()
    # Alabama files 6 for each precinct, but for one county. Alaska files 3 for each polling place.
    # Arizona counts, and Delaware has too few places to tell.
    con.execute("""CREATE TABLE timeseries AS
        SELECT 2024 AS "Year", state AS "State_Abbr", number AS precinct_tot, 2 * number AS pollplace_ed_tot, NULL AS pollplace_tot,
               CASE state WHEN 'AL' THEN 6 * number + CASE WHEN number = 50 THEN 1 ELSE 0 END
                 WHEN 'AZ' THEN 6 * number + number % 4 ELSE 6 * number END AS pworker_tot
        FROM (VALUES ('AK', 60), ('AL', 60), ('AZ', 60), ('DE', 3)) s(state, size), range(1, 61) n(number)
        WHERE number <= size""")
    found = con.sql(
        f'{minimums}) SELECT "State_Abbr" FROM worker_minimums WHERE workers_are_minimum ORDER BY 1'
    )
    assert found.fetchall() == [("AK",), ("AL",)]


def test_a_polling_place_is_in_the_county_its_list_names():
    con = duckdb.connect()
    con.execute("CREATE MACRO county_key(name) AS replace(upper(name), ' COUNTY', '')")
    # Maine's election offices are towns. Penobscot is a town in Hancock County, and also a county.
    con.execute("""
        CREATE TABLE county_codes AS SELECT * FROM (VALUES
          ('23009', 2022, 'ME', 'Hancock County'), ('23019', 2022, 'ME', 'Penobscot County'),
          ('23005', 2022, 'ME', 'Cumberland County')
        ) c(code, version, "State_Abbr", county_name);
        CREATE TABLE jurisdictions AS SELECT 2024 AS "Year", 'ME' AS "State_Abbr",
          'PENOBSCOT' AS "Jurisdiction_Name", '23009' AS county_fips_2020, '23009' AS county_fips_2022;
        CREATE TABLE zip_counties AS SELECT '04401' AS zip5, true AS is_main_county,
          'ME' AS "State_Abbr", '23019' AS county_fips_2022;
        CREATE TABLE cdc_svi AS SELECT '23019' AS county_fips_2022, 3557.0 AS area_sqmi;
        CREATE TABLE publici_sites AS
        SELECT y AS "Year", 'ME' AS "State_Abbr", county_name, town AS jurisdiction_name,
               '1-1' AS precinct_id, town || ' Hall' AS facility_name,
               CASE WHEN town = 'Bangor' AND y = 2014 THEN '2 Elm St' ELSE '1 Main St' END
                 AS facility_street_address, NULL AS facility_zip,
               CASE WHEN town LIKE 'Mail%' THEN 'no place'
                    WHEN county_name = 'Cumberland' AND y = 2014 THEN 'not named'
                    ELSE 'named' END AS place_status
        FROM (VALUES ('Penobscot', 'Bangor'), ('Penobscot', 'Orono'), ('Penobscot', 'Old Town'),
                     ('Hancock', 'Penobscot'), ('Hancock', 'Mail Only'), ('Cumberland', 'Portland'),
                     ('Cumberland', 'Gray')) t(county_name, town), (VALUES (2012), (2014)) e(y)
        UNION ALL
        SELECT y, 'ME', 'Hancock', 'Bar Harbor', 'A' || n, 'Site ' || n, n || ' Main St', NULL, 'named'
        FROM range(1, 9) sites(n), (VALUES (2012), (2016)) e(y)
        UNION ALL
        SELECT 2016, 'ME', 'Hancock', 'Penobscot', '1-1', 'Penobscot Hall', '1 Main St', NULL, 'named'
    """)
    query = (answers.ROOT / "answers" / "tables" / "polling_place_moves.sql").read_text()
    found = con.sql(f"""SELECT county_fips_2022, latest_sites, precincts_per_site_jump_pct,
        round(precincts_moved_share, 2) FROM ({query}) ORDER BY 1""").fetchall()
    # Every town calls its precinct 1-1. Bangor's moved, so a third of the county's did. Cumberland's
    # 2014 list only says "any vote center", so that election isn't compared with the one before.
    # Hancock has 9 places in 2012 and 2016 but 1 in 2014, so its 2014 list is incomplete.
    assert found == [("23005", 2, None, None), ("23009", 9, 0, 0), ("23019", 3, 0, 0.33)]
