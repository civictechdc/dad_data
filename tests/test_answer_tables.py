"""Answer tables that add up rows a publisher lists more than once."""

import duckdb

import answers


def test_rhode_island_batches_counted_together_are_counted_once():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE ri_rla_batches AS SELECT * FROM (VALUES
          (2024, 'Part 1', 'Both', 650.0), (2024, 'Part 2', 'Both', 614.0),
          (2024, 'Both', 'Both', 1264.0), (2024, 'Alone', NULL, 605.0),
          (2026, 'Its parts are not listed', 'Its parts are not listed', 679.0)
        ) b("Year", batch, combined_batch, ballots_in_batch)
    """)
    query = (answers.ROOT / "answers" / "tables" / "rhode_island_audits.sql").read_text()
    con.execute(f"CREATE TABLE audits AS {query}")
    assert con.sql("SELECT batch FROM audits WHERE is_sum").fetchall() == [("Both",)]
    counted = 'SELECT sum(ballots_in_batch) FROM audits WHERE NOT is_sum GROUP BY "Year" ORDER BY 1'
    assert con.sql(counted).fetchall() == [(679.0,), (1869.0,)]
