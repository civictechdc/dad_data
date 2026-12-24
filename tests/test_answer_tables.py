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
