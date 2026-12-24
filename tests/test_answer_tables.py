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
    names += ("mail_rej_late", "mail_rej_novotersign", "mail_rej_nomatchsign")
    con = duckdb.connect()
    con.execute("CREATE MACRO unless(wrong, value) AS CASE WHEN wrong THEN NULL ELSE value END")
    # Alabama's six counties all say 0. Two in Alaska don't. Arizona has too few to tell. Oregon mails
    # every voter a ballot, so nobody voting on Election Day is true there. South Dakota has early voters.
    con.execute(f"""CREATE TABLE placed AS
        SELECT 2024 AS "Year", state AS "State_Abbr", number, {", ".join(f"0 AS {n}" for n in names)}
        FROM (VALUES ('AL', 6), ('AK', 6), ('AZ', 5), ('OR', 6), ('SD', 6)) s(state, size), range(6) n(number)
        WHERE number < size;
        UPDATE placed SET turnout_tot = 50 WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET remov_moved = 9, removed_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET mail_rej_late = 9, rejected_most = 9
          WHERE "State_Abbr" = 'AK' AND number < 2;
        UPDATE placed SET turnout_tot = 50, turnout_allmail = 50 WHERE "State_Abbr" = 'OR'""")
    found = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_tot), count(remov_moved),
        count(remov_novote), count(remov_death), count(*) FILTER (WHERE filed_no_ballots)
        FROM asked WHERE "State_Abbr" < 'OR' GROUP BY 1 ORDER BY 1""").fetchall()
    # No removals for not voting can be true of a whole state, when it gave other reasons. No deaths can't.
    assert found == [("AK", 6, 6, 6, 0, 4), ("AL", 0, 0, 0, 0, 6), ("AZ", 5, 5, 5, 5, 5)]
    # The same goes for the reasons that mail ballots were turned away.
    reasons = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(mail_rej_late),
        count(mail_rej_nomatchsign) FROM asked WHERE "State_Abbr" < 'AZ' GROUP BY 1 ORDER BY 1""")
    assert reasons.fetchall() == [("AK", 6, 6), ("AL", 0, 0)]
    ways = con.sql(f"""WITH {asked}) SELECT "State_Abbr", count(turnout_ed), count(turnout_ev),
        count(turnout_mail), count(mail_count) FROM asked GROUP BY 1 ORDER BY 1""").fetchall()
    assert ways == [
        ("AK", 0, 6, 0, 0),
        ("AL", 0, 6, 0, 0),
        ("AZ", 5, 5, 5, 5),
        ("OR", 6, 6, 6, 0),
        ("SD", 0, 0, 0, 0),
    ]
