"""The answer tables' rules find mistakes made on purpose, and every contract fits its table."""

import csv
import json
from pathlib import Path

from ddk.odcs_sql_counters import row_rule
from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pytest

HERE = Path(__file__).resolve().parents[1] / "answers"
CONTRACTS = {path.stem: json.loads(path.read_text()) for path in (HERE / "contracts").glob("*")}
MAIL = "mart_2_mail_rejection_lost_votes"
LISTS = "mart_3_list_maintenance_policy"
VOTERS = "mart_4_polling_access_voter_exp"
TOWNS = "mart_9_vcu_jurisdictions"
FUNNEL = "mail_lifecycle_funnel_7state"
TYPES = {
    "Int32": "int32",
    "Int64": "int64",
    "Float64": "double",
    "Boolean": "bool",
    "Utf8": "string",
}


def row_rules(table: str) -> list[dict]:
    rules = CONTRACTS[table]["schema"][0].get("quality", [])
    return [rule for rule in rules if row_rule(rule)]


def broken_rules(folder: Path, change: str = "", answer: tuple | None = None) -> dict[str, int]:
    """Make small tables with steady numbers, apply `change`, and count what each rule finds."""
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE dim_state AS SELECT * FROM (VALUES ('AL'), ('WY')) s("State_Abbr");
        CREATE TABLE dim_county_2022 AS SELECT "State_Abbr", code || n AS county_fips_2022,
          'County ' || n AS county_name
          FROM (VALUES ('AL', '0100'), ('WY', '5600')) s("State_Abbr", code), range(1, 5) c(n);
        CREATE TABLE places AS SELECT * FROM range(2010, 2026, 2) y("Year"), dim_county_2022;
        CREATE TABLE {MAIL} AS SELECT places.*, 1000 AS eavs_mail_trans_tot, 900 AS eavs_mail_ret,
          880 AS eavs_mail_count, 270 AS eavs_mail_rej_tot, 0.02 AS eavs_mail_rejection_rate
          FROM places;
        CREATE TABLE {LISTS} AS SELECT places.*, 9000 AS eavs_regist_tot, 8000 AS eavs_regist_actv,
          600 AS eavs_remov_tot, 700 AS eavs_confnotc_tot, 0.07 AS eavs_purge_rate_tot FROM places;
        CREATE TABLE {VOTERS} AS SELECT places.*, 6000 AS eavs_turnout_tot,
          4000 AS eavs_turnout_ed, 1200 AS eavs_turnout_ev, 800 AS eavs_turnout_mail,
          NULL AS eavs_pworker_tot FROM places;
        CREATE TABLE {TOWNS} AS SELECT DISTINCT "Year", "State_Abbr" FROM places;
        CREATE TABLE {FUNNEL} AS SELECT places.*, "Year" || '_general' AS election_id FROM places;
        CREATE TABLE checked_answers (rule VARCHAR, years VARCHAR, state_abbr VARCHAR,
          item VARCHAR, reason VARCHAR);
    """)
    if answer:
        con.execute("INSERT INTO checked_answers VALUES (?, ?, ?, ?, 'Checked')", answer)
    con.execute(change)
    datasets, files = [], {}
    checked = [MAIL, LISTS, VOTERS, TOWNS, FUNNEL]
    for name in [*checked, "dim_state", "dim_county_2022", "checked_answers"]:
        files[name] = folder / f"{name}.parquet"
        con.execute(f"COPY {name} TO '{files[name]}' (FORMAT parquet)")
        rules = row_rules(name) if name in checked else []
        datasets.append({"name": name, "alias": name, "properties": [], "quality": rules})
    report = evaluate_catalog_quality(
        {"datasets": datasets}, parquet_map=files, include_join_metrics=False
    )
    assert report["rules_checked"] == sum(len(row_rules(name)) for name in checked)
    assert not report["unmapped_count"]
    return {f"{v['alias']}.{v['rule_id']}": v["observed"] for v in report["violations"]}


def test_steady_tables_break_no_rule(tmp_path):
    assert broken_rules(tmp_path) == {}


STATE = """WHERE "Year" = 2016 AND "State_Abbr" = 'WY'"""
COUNTY = """WHERE "Year" = 2016 AND county_fips_2022 = '56001'"""
MISTAKES = [
    (f"DELETE FROM {MAIL} {STATE}", f"{MAIL}.every_state_and_year", "all"),
    (f"DELETE FROM {TOWNS} {STATE}", f"{TOWNS}.every_state_and_year", "all"),
    (f"DELETE FROM {VOTERS} {COUNTY}", f"{VOTERS}.every_county", "56001"),
    (f"DELETE FROM {FUNNEL} {COUNTY}", f"{FUNNEL}.every_county", "56001"),
    (
        f"UPDATE {VOTERS} SET eavs_turnout_tot = 0 {STATE}",
        f"{VOTERS}.state_total_fits",
        "eavs_turnout_tot",
    ),
    (
        f"UPDATE {LISTS} SET eavs_confnotc_tot = 9000 {STATE}",
        f"{LISTS}.state_total_fits",
        "eavs_confnotc_tot",
    ),
    (
        f"UPDATE {MAIL} SET eavs_mail_rejection_rate = 0.6 {COUNTY}",
        f"{MAIL}.mail_rejections_fit",
        "56001",
    ),
    (
        f"UPDATE {LISTS} SET eavs_purge_rate_tot = 0.7 {COUNTY}",
        f"{LISTS}.removals_fit",
        "56001",
    ),
]


@pytest.mark.parametrize(("change", "rule", "item"), MISTAKES)
def test_each_mistake_is_found_until_it_is_answered(tmp_path, change, rule, item):
    assert broken_rules(tmp_path, change) == {rule: 1}
    name = rule.split(".")[1]
    assert broken_rules(tmp_path, change, (name, "2014 2016", "AL WY", f"other {item}")) == {}
    for other in [("2018", "WY", item), ("2016", "AL", item), ("2016", "WY", "other")]:
        assert broken_rules(tmp_path, change, (name, *other)) == {rule: 1}


def test_a_doubled_total_is_a_real_change(tmp_path):
    change = f"UPDATE {VOTERS} SET eavs_turnout_mail = 1600 {STATE}"
    assert broken_rules(tmp_path, change) == {}


def test_contracts_have_the_columns_and_key_of_their_table():
    outputs = json.loads((HERE / "outputs.json").read_text())
    assert CONTRACTS.keys() == outputs.keys() | {"checked_answers"}
    for name, output in outputs.items():
        columns, key = {}, {}
        for column in CONTRACTS[name]["schema"][0]["properties"]:
            for link in column.get("authoritativeDefinitions", []):
                shared = json.loads((HERE / "contracts" / link["url"]).read_text())
                column = shared | column
            assert column["description"], (name, column["name"])
            columns[column["name"]] = TYPES[column["physicalType"]]
            if column.get("primaryKey"):
                key[column["primaryKeyPosition"]] = column["name"]
        assert columns == output["schema"], name
        assert [key[i] for i in sorted(key)] == output["order"], name


def test_each_answer_names_a_rule_and_gives_a_reason():
    rules = {rule["id"] for table in CONTRACTS for rule in row_rules(table)}
    with (HERE / "checked_answers.csv").open() as file:
        for answer in csv.DictReader(file):
            assert answer["rule"] in rules and answer["reason"].endswith("."), answer
