"""Every rule about a table's own rows finds a mistake made on purpose.

`broken_rows.json` has, for each rule, rows that are right, and for each column of a row a value that
breaks the rule. Its rows come from the published tables. Rules that list the wrong rows are tested in
`test_answer_rules.py`.
"""

import json
from pathlib import Path

from ddk.odcs_sql_counters import row_rule
import duckdb
import pytest

import answers

ROWS = json.loads((Path(__file__).parent / "broken_rows.json").read_text())
# Rules that need more than one row, with right rows and then wrong ones.
SCORES, AUDITS = (
    "transparency_scorecard_jurisdiction",
    "verified_voting_dre_audit_2024_jurisdiction",
)
PLACES = """CREATE TABLE {} AS SELECT 2024 AS "Year", 'WY' AS "State_Abbr", 5 AS n_reported,
  1 AS n_not_available, 6 AS n_applicable, 1 AS n_blank_other, 1 AS n_filled_in FROM range(2)"""
TABLES = {
    "bridge_county_2020_2022.connecticut_towns": (
        "SELECT 169 AS ct_town_count",
        ["SELECT 168 AS ct_town_count"],
    ),
    "cvr_county_ballot_method_summary.k11_stratum_slack": (
        """SELECT 2024 AS "Year", 'MI' AS "State_Abbr", '26045' AS geo_code,
           'general' AS election_type, 'official' AS trust_lane, true AS is_suppressed,
           NULL::BIGINT AS ballots_cast, 13 AS county_total_ballots FROM range(2)""",
        [
            "SELECT * FROM right_rows LIMIT 1",
            "SELECT * REPLACE (11 AS county_total_ballots) FROM right_rows",
            "SELECT * REPLACE (12 AS county_total_ballots) FROM right_rows",
            "SELECT * FROM right_rows UNION ALL SELECT * FROM right_rows LIMIT 3",
            "SELECT * FROM right_rows UNION ALL SELECT * REPLACE (14 AS county_total_ballots) FROM right_rows",
            "SELECT * FROM right_rows UNION ALL SELECT * REPLACE (NULL AS county_total_ballots) FROM right_rows",
            """SELECT * REPLACE (111 AS county_total_ballots) FROM right_rows UNION ALL
               SELECT * REPLACE (false AS is_suppressed, 50 AS ballots_cast, 111 AS county_total_ballots) FROM right_rows""",
            # Both counts and their complements are safe, but 50 + 50 is not 120.
            """SELECT * REPLACE (false AS is_suppressed, 50 AS ballots_cast,
               120 AS county_total_ballots) FROM right_rows""",
        ],
    ),
    "dim_cd_118.cd_name:unique": (
        "SELECT unnest(['Ohio 1', 'Ohio 2']) AS cd_name",
        ["SELECT unnest(['Ohio 1', 'Ohio 1']) AS cd_name", "SELECT NULL AS cd_name"],
    ),
    "dim_postal_district.report_name:unique": (
        "SELECT unnest(['Ohio 1', 'Ohio 2']) AS report_name",
        ["SELECT unnest(['Ohio 1', 'Ohio 1']) AS report_name", "SELECT NULL AS report_name"],
    ),
    "mart_4_polling_access_voter_exp.mart4-noncontinuous-telemetry-no-continuous-minutes": (
        """SELECT 'continuous' AS polling_wait_telemetry_scale_type,
           12.5 AS polling_wait_minutes_live_mean, 30.5 AS polling_wait_minutes_live_p90""",
        [
            """SELECT * REPLACE ('categorical_text' AS polling_wait_telemetry_scale_type,
               NULL AS polling_wait_minutes_live_mean) FROM right_rows""",
            """SELECT * REPLACE ('coded_interval_right_censored' AS polling_wait_telemetry_scale_type,
               NULL AS polling_wait_minutes_live_p90) FROM right_rows""",
        ],
    ),
    "mart_8_cd_rollups_cvr_forensics.mart8-cvr-single-canonical-row": (
        """SELECT 'cvr_state_summary' AS metric_name, 2024 AS "Year", '0401' AS cd_geoid,
           true AS has_cvr_forensics, 9 AS cvr_ballot_contest_evaluations, 1 AS cvr_residual_votes""",
        [
            "SELECT * FROM right_rows, range(2)",
            "SELECT * REPLACE ('turnout' AS metric_name) FROM right_rows",
        ],
    ),
    "transparency_scorecard_state.adds_up_jurisdictions": (
        """SELECT 2024 AS "Year", 'WY' AS "State_Abbr", 2 AS jurisdictions, 10 AS reported,
           2 AS not_available, 12 AS applicable_cells, 2 AS blank_other, 2 AS filled_in""",
        [
            f"SELECT * REPLACE (3 AS {column}) FROM right_rows"
            for column in (
                "jurisdictions",
                "reported",
                "not_available",
                "applicable_cells",
                "blank_other",
                "filled_in",
            )
        ],
    ),
    "transparency_trend_state.trend-same-questions": (
        """SELECT * FROM (VALUES ('GA', 2022, '2020, 2022, 2024', 'every_survey', 268),
             ('GA', 2024, '2020, 2022, 2024', 'every_survey', 268), ('DE', 2024, '2020, 2022, 2024', 'every_survey', 268),
             ('GA', 2022, '2022, 2024', 'newer', 36), ('GA', 2024, '2022, 2024', 'newer', 36), ('GA', 2024, '2024', 'newer', 85)
           ) AS t ("State_Abbr", "Year", asked_in, question_group, questions)""",
        [
            """SELECT * REPLACE (CASE WHEN "Year" = 2022 THEN 267 ELSE questions END AS questions) FROM right_rows""",
            """SELECT * REPLACE (CASE WHEN "Year" = 2022 THEN 'dropped' ELSE question_group END AS question_group) FROM right_rows""",
            # All newer questions in one group: 36 in 2022 and 121 in 2024.
            """SELECT "State_Abbr", "Year", CASE question_group WHEN 'newer' THEN '2022, 2024' ELSE asked_in END AS asked_in,
                 question_group, sum(questions) AS questions FROM right_rows GROUP BY ALL""",
        ],
    ),
    "ut_nvra_panel_cohorts.ut_no_single_suppressed_county_month": (
        """SELECT 2026 AS "Year", 'UT' AS "State_Abbr", '49003' AS county_fips_2022,
           '2026-02-01' AS snapshot_date, true AS k_suppressed FROM range(2)""",
        [
            """SELECT 2026 AS "Year", 'UT' AS "State_Abbr", '49003' AS county_fips_2022,
               '2026-02-01' AS snapshot_date, true AS k_suppressed
               UNION ALL
               SELECT 2026, 'UT', '49003', '2026-02-01', false"""
        ],
    ),
    "verified_voting_dre_audit_2024_state.adds_up_jurisdictions": (
        """SELECT 2024 AS "Year", 'WY' AS "State_Abbr", 2 AS eavs_jurisdictions""",
        ["SELECT * REPLACE (3 AS eavs_jurisdictions) FROM right_rows"],
    ),
}


def sql_rules() -> dict[str, dict[str, str]]:
    """The SQL of each rule, by table and rule. A shared rule is there once for each table."""
    rules = {}
    for table, path in answers.CONTRACTS.items():
        schema = json.loads(path.read_text())["schema"][0]
        for rule in schema.get("quality", []):
            if rule["type"] == "sql" and not row_rule(rule):
                rules.setdefault(rule["id"], {})[table] = rule["query"]
        for column in answers.contract_columns(table):
            for rule in column.get("quality", []):
                if rule["type"] == "sql":
                    query = rule["query"].replace("${column}", f'"{column["name"]}"')
                    rules.setdefault(rule["id"], {})[table] = query
    return rules


RULES = sql_rules()


def found(con: duckdb.DuckDBPyConnection, query: str, rows: str) -> int:
    return con.execute(query.replace("${object}", f"({rows})")).fetchone()[0]


@pytest.mark.parametrize("name", ROWS)
def test_each_wrong_value_is_found(name):
    table, rule = name.split(".", 1)
    types = {
        c["name"]: answers.PHYSICAL_TO_SQL[c["physicalType"]]
        for c in answers.contract_columns(table)
    }
    con = duckdb.connect()

    def count(row: dict) -> int:
        con.execute(
            "CREATE OR REPLACE TEMP TABLE one AS SELECT "
            + ", ".join(f'CAST(? AS {types[column]}) AS "{column}"' for column in row),
            list(row.values()),
        )
        return found(con, RULES[rule][table], "SELECT * FROM one")

    for case in ROWS[name]:
        assert count(case["row"]) == 0
        for column, value in case["wrong"].items():
            assert count(case["row"] | {column: value}) == 1, column


@pytest.mark.parametrize("name", TABLES)
def test_each_wrong_table_is_found(name):
    table, rule = name.split(".", 1)
    query = RULES.get(rule, {}).get(table)
    if not query:
        rules = json.loads(answers.CONTRACTS[table].read_text())["schema"][0]["quality"]
        query = next(each["query"] for each in rules if each["id"] == rule)
    con = duckdb.connect()
    for places in (SCORES, AUDITS):
        con.execute(PLACES.format(places))
    right, wrong = TABLES[name]
    con.execute(f"CREATE TABLE right_rows AS {right}")
    assert found(con, query, "SELECT * FROM right_rows") == 0
    for rows in wrong:
        assert found(con, query, rows) > 0, rows


def test_every_rule_has_a_mistake():
    tested = {tuple(name.split(".", 1)) for name in [*ROWS, *TABLES]}
    queries = {(rule, query) for rule, tables in RULES.items() for query in tables.values()}
    covered = {(rule, RULES[rule][table]) for table, rule in tested if rule in RULES}
    assert queries - covered == set()
