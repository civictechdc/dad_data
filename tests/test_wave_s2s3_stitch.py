"""Regression tests for Wave S2+S3 shared manifest stitch and cross-table guardrails."""

import json
from pathlib import Path

from ddk.odcs_sql_counters import row_rule
import duckdb
import pyarrow.parquet as pq
from test_answer_rules import row_rules
from test_catalog_links import SETTINGS, build_catalog

import answers
import catalog_links
import publish


def test_write_check_tables_excludes_null_state_abbr_federal_rows(tmp_path: Path) -> None:
    con = duckdb.connect(config={"threads": 1})
    con.execute("""
        CREATE TABLE leg_t AS SELECT * FROM (VALUES
            (2024, 'CA', 'CA', false, 100),
            (2024, 'US', NULL::VARCHAR, true, 25),
            (2026, 'CA', 'CA', false, 120),
            (2026, 'US', NULL::VARCHAR, true, 30)
        ) t ("Year", jurisdiction_code, "State_Abbr", is_federal_congress, bill_count)
    """)
    schemas = {
        "leg_t": [
            {"name": "Year", "physicalType": "Int64", "primaryKey": True},
            {"name": "jurisdiction_code", "physicalType": "Utf8", "primaryKey": True},
            {"name": "State_Abbr", "physicalType": "Utf8"},
            {"name": "is_federal_congress", "physicalType": "Boolean"},
            {"name": "bill_count", "physicalType": "Int64"},
        ]
    }
    answers.write_check_tables(con, tmp_path, tables=schemas)
    for fname in ("numbers_by_state.parquet", "values_by_place.parquet"):
        tbl = pq.read_table(tmp_path / fname)
        assert tbl.num_rows > 0
        assert tbl["State_Abbr"].null_count == 0
        assert set(tbl["State_Abbr"].to_pylist()) == {"CA"}


def test_new_2026_companions_do_not_break_eavs_newest_year_or_county_rules(tmp_path: Path) -> None:
    """2026 non-EAVS tables pass check-table rules while EAVS marts stay pinned to 2024."""
    con = duckdb.connect(config={"threads": 1})
    states = ["AL", "CA", "FL", "GA", "ME", "NV", "NY", "OH", "PA", "TX", "UT", "WA"]
    territories = ["AS", "GU", "MP", "PR", "VI"]
    values_sql = ", ".join(f"('{s}')" for s in states + territories)
    con.execute(f"""
        CREATE TABLE dim_state AS SELECT s AS "State_Abbr" FROM (VALUES {values_sql}) t(s);
        CREATE TABLE dim_county_2022 AS SELECT * FROM (VALUES
            ('ME', '23001', 'Androscoggin County'), ('ME', '23005', 'Cumberland County'),
            ('NV', '32003', 'Clark County'), ('NV', '32031', 'Washoe County'),
            ('UT', '49035', 'Salt Lake County'), ('UT', '49049', 'Utah County')
        ) t("State_Abbr", county_fips_2022, county_name);
        CREATE TABLE mart_1_turnout_residual_votes AS
            SELECT 2024 AS "Year", "State_Abbr", 100.0 AS eavs_turnout_tot FROM dim_state;
        CREATE TABLE state_election_legislation AS
            SELECT 2026 AS "Year", "State_Abbr" AS jurisdiction_code, "State_Abbr",
                   false AS is_federal_congress, 10 AS legiscan_bill_count
            FROM dim_state WHERE "State_Abbr" NOT IN ('AS', 'GU', 'MP', 'PR', 'VI')
            UNION ALL SELECT 2026, 'US', NULL::VARCHAR, true, 50;
        CREATE TABLE federal_voting_judges_summary AS
            SELECT 2026 AS "Year", '1' AS federal_circuit, "State_Abbr", 5 AS fjc_voting_cases_filed_count
            FROM dim_state WHERE "State_Abbr" NOT IN ('AS', 'GU', 'MP', 'VI');
        CREATE TABLE me_absentee_panel_cohorts AS SELECT 2026 AS "Year", 'ME' AS "State_Abbr",
            '23005' AS county_fips_2022, '2026-10-01' AS snapshot_date, 'snapshot_trajectory' AS cohort_view,
            'ACT' AS ballot_status, 'ALL_PARTIES_UNSPLIT' AS party, 'ALL_REASONS_UNSPLIT' AS status_reason,
            50 AS panel_ballot_records;
        CREATE TABLE ut_nvra_panel_cohorts AS SELECT 2026 AS "Year", 'UT' AS "State_Abbr",
            '49035' AS county_fips_2022, '2026-10-01' AS snapshot_date, 'MOVED' AS removal_reason,
            50 AS panel_removal_records;
        CREATE TABLE nv_washoe_mail_cure_transit AS SELECT 2026 AS "Year", 'NV' AS "State_Abbr",
            '32031' AS county_fips_2022, '2026_general' AS election_id, 'cure_status' AS metric_kind,
            'CURED' AS metric_value, 50 AS ballot_records;
        CREATE TABLE mail_ballot_state_totals AS
            SELECT 2024 AS "Year", 'NC' AS "State_Abbr", '2024_general' AS election_id,
                   'domestic_mail' AS mail_channel, 1000.0 AS ballots_sent, 800.0 AS ballots_returned,
                   750.0 AS ballots_counted, 50.0 AS ballots_rejected
            UNION ALL
            SELECT 2026, 'NC', '2026_general', 'domestic_mail', 900.0, 720.0, 680.0, 40.0;
    """)
    table_names = [
        "mart_1_turnout_residual_votes",
        "state_election_legislation",
        "federal_voting_judges_summary",
        "me_absentee_panel_cohorts",
        "ut_nvra_panel_cohorts",
        "nv_washoe_mail_cure_transit",
        "mail_ballot_state_totals",
    ]
    tables = {}
    for name in table_names:
        cols = {row[0] for row in con.execute(f"DESCRIBE {name}").fetchall()}
        tables[name] = [c for c in answers.contract_columns(name) if c["name"] in cols]
    answers.write_check_tables(con, tmp_path, tables=tables)
    con.register("checked_answers", answers.given_reasons())
    con.read_parquet(str(tmp_path / "numbers_by_state.parquet")).create_view("numbers_by_state")
    con.read_parquet(str(tmp_path / "values_by_place.parquet")).create_view("values_by_place")
    assert con.execute(
        'SELECT count(*) FROM numbers_by_state WHERE "State_Abbr" IS NULL'
    ).fetchone() == (0,)
    assert con.execute(
        'SELECT count(*) FROM values_by_place WHERE "State_Abbr" IS NULL'
    ).fetchone() == (0,)
    for rule_id in ("same_newest_year", "every_state_and_year"):
        [rule] = [r for r in row_rules("numbers_by_state") if r["id"] == rule_id]
        assert con.execute(rule["query"].replace("${object}", "numbers_by_state")).fetchone() == (
            0,
        ), rule_id
    [every_county] = [r for r in row_rules("values_by_place") if r["id"] == "every_county"]
    assert con.execute(
        every_county["query"].replace("${object}", "values_by_place")
    ).fetchone() == (0,)


def test_federal_judges_pre_1988_guard_negative_control_and_unused_reasons(tmp_path: Path) -> None:
    """Pre-1988 partial FJC bench years (>10 states) pass, 2026 missing state fails, and reasons stay used."""
    con = duckdb.connect(config={"threads": 1})
    states_15 = [
        "AL",
        "CA",
        "CO",
        "FL",
        "GA",
        "IL",
        "ME",
        "MI",
        "NC",
        "NV",
        "NY",
        "OH",
        "PA",
        "TX",
        "WY",
    ]
    partial_1987 = states_15[:12]  # > 10 states, intentionally omits PA, TX, WY, PR
    territories = ["AS", "GU", "MP", "PR", "VI"]
    dim_sql = ", ".join(f"('{s}')" for s in states_15 + territories)
    partial_sql = ", ".join(f"('{s}')" for s in partial_1987)
    con.execute(f"""
        CREATE TABLE dim_state AS SELECT s AS "State_Abbr" FROM (VALUES {dim_sql}) t(s);
        CREATE TABLE federal_voting_judges_summary AS
            SELECT 1987 AS "Year", '1' AS federal_circuit, s AS "State_Abbr",
                   2 AS fjc_voting_cases_filed_count
            FROM (VALUES {partial_sql}) t(s)
            UNION ALL
            SELECT 2026 AS "Year", '1' AS federal_circuit, "State_Abbr",
                   5 AS fjc_voting_cases_filed_count
            FROM dim_state WHERE "State_Abbr" NOT IN ('AS', 'GU', 'MP', 'VI');
    """)
    cols = {row[0] for row in con.execute("DESCRIBE federal_voting_judges_summary").fetchall()}
    schema = {
        "federal_voting_judges_summary": [
            c
            for c in answers.contract_columns("federal_voting_judges_summary")
            if c["name"] in cols
        ]
    }
    answers.write_check_tables(con, tmp_path, tables=schema)
    con.read_parquet(str(tmp_path / "numbers_by_state.parquet")).create_view("numbers_by_state")
    assert con.execute(
        """SELECT count(DISTINCT "State_Abbr") FROM numbers_by_state
           WHERE "table" = 'federal_voting_judges_summary' AND "Year" = 1987"""
    ).fetchall() == [(12,)]

    [rule] = [r for r in row_rules("numbers_by_state") if r["id"] == "every_state_and_year"]
    query_sql = rule["query"].replace("${object}", "numbers_by_state")
    rows_sql = row_rule(rule)["rows"].replace("${object}", "numbers_by_state")

    all_reasons = answers.given_reasons()
    con.execute("CREATE OR REPLACE VIEW checked_answers AS SELECT * FROM all_reasons")
    assert con.execute(query_sql).fetchall() == [(0,)]

    # Non-vacuous negative control: dropping WY in 2026 must trigger every_state_and_year.
    con.execute("""
        CREATE OR REPLACE TABLE federal_voting_judges_summary_missing AS
        SELECT * FROM federal_voting_judges_summary
        WHERE NOT ("Year" = 2026 AND "State_Abbr" = 'WY')
    """)
    con.execute("DROP TABLE federal_voting_judges_summary")
    con.execute(
        "ALTER TABLE federal_voting_judges_summary_missing RENAME TO federal_voting_judges_summary"
    )
    missing_dir = tmp_path / "missing_wy"
    missing_dir.mkdir()
    answers.write_check_tables(con, missing_dir, tables=schema)
    con.read_parquet(str(missing_dir / "numbers_by_state.parquet")).create_view("numbers_by_state")
    assert con.execute(query_sql).fetchall() == [(1,)]
    assert con.execute(rows_sql).fetchall() == [
        ("federal_voting_judges_summary", 2026, "WY", "all")
    ]

    # Restore complete 2026 view and verify every checked_answers.csv FJC reason (AS GU MP VI) is used.
    con.read_parquet(str(tmp_path / "numbers_by_state.parquet")).create_view("numbers_by_state")
    fjc_reasons = all_reasons[all_reasons["table"] == "federal_voting_judges_summary"].copy()
    assert set(fjc_reasons["state_abbr"]) == {"AS", "GU", "MP", "VI"}
    assert (
        answers.unused_reasons(con, [("every_state_and_year", rows_sql)], reasons=fjc_reasons) == []
    )


def test_wave_s2s3_added_tables_link_and_build_valid_ddk_catalog(tmp_path: Path) -> None:
    new_tables = (
        "me_absentee_panel_cohorts",
        "ut_nvra_panel_cohorts",
        "nv_washoe_mail_cure_transit",
        "cd_zcta_manski_bounds",
        "state_election_legislation",
        "federal_voting_judges_summary",
    )
    added = {name: SETTINGS["added"][name] for name in new_tables}
    base_names = sorted(
        {
            target
            for spec in added.values()
            for target in (spec["like"], *spec["links"].values(), *spec["made_from"])
        }
    )
    words = json.loads((publish.ROOT / "wording.json").read_text(encoding="utf-8"))
    sources = json.loads((publish.ROOT / "publishers.json").read_text(encoding="utf-8"))

    def _base_table(name: str) -> dict:
        contract = publish.public_contract(name)
        if "dataGranularityDescription" not in contract["schema"][0]:
            contract["schema"][0]["dataGranularityDescription"] = words[name]["row_meaning"]
        return publish.described_by(contract) | {
            "contract_object": name,
            "table_name": name.replace("_", "-"),
            "catalog_id": f"urn:x:dataset:{name.replace('_', '-')}",
            "members": [{"sha256": None}],
        }

    tables = [_base_table(name) for name in base_names]
    topics = [
        {"id": tid, "label": tid}
        for tid in sorted({t for spec in added.values() for t in spec["topics"]})
    ]
    records = [
        {
            "target": {"datasetId": t["catalog_id"], "kind": "dataset"},
            "topics": topics,
            "coverage": {"geography": "U.S."},
            "updateFrequency": "Periodic",
        }
        for t in tables
    ]
    descriptor = {
        "project_id": "urn:x:project",
        "tables": tables,
        "identities": [
            {
                "dataset": t["table_name"],
                "kind": "key",
                "scope": "dataset_version",
                "meaning": "Primary key.",
                "fields": publish.key_fields(t["contract_object"]),
            }
            for t in tables
        ],
        "relationships": [],
        "derivations": [],
        "extensions": {"urn:ddk:publisher:discovery": {"schemaVersion": 1, "records": records}},
    }
    publish.add_tables(descriptor, [], added)
    publish.add_wording(descriptor["tables"], words)
    publish.add_sources(descriptor, words, sources)
    added_aliases = {n.replace("_", "-") for n in new_tables}
    assert added_aliases.isdisjoint(catalog_links.unlinked_tables(descriptor))
    del descriptor["extensions"]
    catalog = build_catalog(descriptor, tmp_path)
    assert added_aliases <= {d["alias"] for d in catalog["datasets"]}
    linked_sources = {r["source"]["dataset"] for r in catalog["relationships"]}
    assert added_aliases <= linked_sources
