"""FJC voting cases and judicial bench joins in the public answers."""

import json
from pathlib import Path

import duckdb
import pytest
from test_answer_tables import add_functions

ROOT = Path(__file__).resolve().parents[1]


def test_gold_federal_voting_judges_summary_sql_isolates_scdb_and_preserves_unmatched() -> None:
    sql = (ROOT / "answers" / "tables" / "federal_voting_judges_summary.sql").read_text(
        encoding="utf-8"
    )
    assert "federal_voting_cases" not in sql
    con = duckdb.connect(":memory:")
    add_functions(con, "election_day")
    con.execute(
        """
        CREATE TABLE purcell_litigation_cases AS SELECT * FROM (VALUES
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-08-01', '2024-10-15', false, false),
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-09-01', NULL, false, false),
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-10-01', '2024-09-01', false, false),
          ('fjc_idb_nos_441', 2024, NULL, 'FL', '2024-08-10', '2024-09-20', false, false),
          ('fjc_idb_nos_441', 2024, '6', 'MI', '2024-09-05', NULL, false, false),
          ('fjc_idb_nos_441', 2024, '6', 'MI', '2024-09-06', NULL, false, false),
          ('fjc_idb_nos_441', 2024, '6', 'MI', '2024-11-05', NULL, false, false),
          ('fjc_idb_nos_441', 2024, '6', 'MI', '2024-11-06', NULL, false, false),
          ('fjc_idb_nos_441', 2023, '6', 'MI', '2023-10-01', NULL, false, false),
          ('fjc_idb_nos_441', 2022, '6', 'MI', '2022-11-08', NULL, false, false),
          ('fjc_idb_nos_441', 2022, '6', 'MI', '2022-11-09', NULL, false, false),
          ('scdb_2026_01', 2024, '9', 'CA', NULL, '2024-06-28', true, true)
        ) t(source_feed, "Year", federal_circuit, "State_Abbr", date_filed, date_decided,
            purcell_mentioned_flag, emergency_relief_flag);

        CREATE TABLE federated_fjc_judges AS SELECT * FROM (VALUES
          (2024, '9', 'CA', 'federal_district', 40::BIGINT, 20::BIGINT, 60::BIGINT, 0.7::DOUBLE, 0.3::DOUBLE, 2::BIGINT, 3::BIGINT),
          (2024, '9', 'US', 'federal_appellate', 29::BIGINT, 18::BIGINT, 47::BIGINT, 0.55::DOUBLE, 0.45::DOUBLE, 1::BIGINT, 1::BIGINT)
        ) t("Year", federal_circuit, "State_Abbr", court_level, active_judge_count, senior_judge_count,
            total_serving_judge_count, active_dem_appointed_share, active_rep_appointed_share,
            senior_status_transitions_in_year, vacancy_events_in_year);
        """
    )
    rows = con.sql(sql).to_arrow_table().to_pylist()
    by_key = {(r["Year"], r["federal_circuit"], r["State_Abbr"]): r for r in rows}
    # CA matched both district and circuit bench; planted SCDB row MUST NOT enter counts!
    ca = by_key[(2024, "9", "CA")]
    assert ca["fjc_voting_cases_filed_count"] == 3
    assert ca["fjc_voting_cases_terminated_count"] == 1
    assert ca["purcell_fjc_case_count"] == 1
    assert ca["purcell_fjc_mentioned_count"] == 0
    assert ca["has_fjc_district_bench_row"] is True
    assert ca["district_active_judge_count"] == 40
    assert ca["circuit_active_judge_count"] == 29
    assert ca["data_license"] == "Public domain, as a U.S. government work"

    # Unmatched blank-circuit FL case stays visible with federal_circuit='UNKNOWN' and bench_row=False!
    fl = by_key[(2024, "UNKNOWN", "FL")]
    assert fl["purcell_fjc_case_count"] == 0
    assert fl["fjc_voting_cases_filed_count"] == 1
    assert fl["fjc_voting_cases_terminated_count"] == 1
    assert fl["has_fjc_district_bench_row"] is False
    assert fl["district_active_judge_count"] is None

    # Both endpoints count. Off-year filings stay in the all-filings column.
    assert by_key[(2024, "6", "MI")]["fjc_voting_cases_filed_count"] == 4
    assert by_key[(2024, "6", "MI")]["purcell_fjc_case_count"] == 2
    assert by_key[(2022, "6", "MI")]["purcell_fjc_case_count"] == 1
    assert by_key[(2023, "6", "MI")]["purcell_fjc_case_count"] == 0

    # Validate SQL quality rules from answers/contracts/federal_voting_judges_summary.json.
    contract = json.loads(
        (ROOT / "answers" / "contracts" / "federal_voting_judges_summary.json").read_text(
            encoding="utf-8"
        )
    )
    con.register("out_tbl", con.sql(sql).to_arrow_table())
    for rule in contract["schema"][0]["quality"]:
        if rule["type"] == "sql":
            assert con.execute(rule["query"].replace("${object}", "out_tbl")).fetchone() == (
                rule["mustBe"],
            )


def test_mart_7_fjc_district_join_excludes_appellate_and_avoids_fanout() -> None:
    from test_answer_tables import answer_sql, one_county_of_mart_7

    con = one_county_of_mart_7()
    # Add an appellate row AND a SCOTUS row to prove mart_7 strictly joins federal_district only.
    con.execute(
        """
        INSERT INTO federated_fjc_judges VALUES
          (2024, 'CT', 'federal_appellate', 99, 99, 50, 49, 10),
          (2024, 'US', 'scotus', 9, 0, 3, 6, 0)
        """
    )
    mart7_sql = answer_sql("mart_7_equity_disability_tribal_litigation").replace(
        "make_array(", "list_value("
    )
    rows = con.execute(
        f"""
        SELECT state_fjc_district_active_judges, state_fjc_district_senior_judges,
               state_fjc_district_dem_appointed_share, state_fjc_district_rep_appointed_share,
               state_fjc_district_vacancy_events
        FROM ({mart7_sql})
        """
    ).fetchall()
    assert rows == [(8, 5, pytest.approx(0.75), pytest.approx(0.25), 1)]
