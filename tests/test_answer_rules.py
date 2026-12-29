"""The answer tables' rules find mistakes made on purpose, and every contract fits its table."""

from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3

from ddk.odcs_sql_counters import row_rule
from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pytest

import answers

HERE = Path(__file__).resolve().parents[1] / "answers"
CONTRACTS = {path.stem: json.loads(path.read_text()) for path in (HERE / "contracts").glob("*")}
MAIL = "mart_2_mail_rejection_lost_votes"
LISTS = "mart_3_list_maintenance_policy"
VOTERS = "mart_4_polling_access_voter_exp"
TOWNS = "mart_9_vcu_jurisdictions"
FUNNEL = "mail_lifecycle_funnel_7state"
SHOCKS = "county_polling_shock_features"
BUDGETS = "county_election_budgets_harmonized"
SMALL = [
    "dim_state",
    "dim_county_2020",
    "dim_county_2022",
    "bridge_county_2020_2022",
    "dim_cd_118",
    "dim_cd_119",
    "dim_vcu_jurisdiction",
    MAIL,
    LISTS,
    VOTERS,
    TOWNS,
    FUNNEL,
    BUDGETS,
    SHOCKS,
]


def row_rules(table: str) -> list[dict]:
    rules = CONTRACTS[table]["schema"][0].get("quality", [])
    return [rule for rule in rules if row_rule(rule)]


def broken_rules(
    folder: Path, monkeypatch, change: str = "", reasons: list[tuple] = ()
) -> dict[str, int]:
    """Make small tables with steady numbers, apply `change`, and count what each rule finds."""
    con = duckdb.connect()
    con.execute(f"""
        CREATE TABLE dim_state AS SELECT code AS "State_Abbr", lpad(n::VARCHAR, 2, '0') AS state_fips
          FROM (SELECT unnest(['AL', 'AZ', 'CA', 'DE', 'FL', 'GA', 'HI', 'IA', 'KS', 'LA', 'MD', 'WY'])
            AS code, generate_subscripts(range(12), 1) AS n);
        CREATE TABLE dim_county_2022 AS SELECT dim_state.*, state_fips || '00' || n AS county_fips_2022,
          'County ' || n AS county_name FROM dim_state, range(1, 5) c(n);
        CREATE TABLE dim_county_2020 AS
          SELECT "State_Abbr", state_fips, county_fips_2022 AS county_fips_2020 FROM dim_county_2022;
        CREATE TABLE bridge_county_2020_2022 AS
          SELECT "State_Abbr", county_fips_2022, county_fips_2022 AS county_fips_2020
          FROM dim_county_2022;
        CREATE TABLE dim_cd_118 AS SELECT "State_Abbr", state_fips, '01' AS cd_code,
          state_fips || '01' AS cd_geoid_118, state_fips || '01' AS hud_cd_geoid
          FROM dim_state;
        CREATE TABLE dim_cd_119 AS SELECT "State_Abbr", state_fips, '01' AS cd_code,
          state_fips || '01' AS cd_geoid_119, state_fips || '01' AS hud_cd_geoid
          FROM dim_state;
        CREATE TABLE dim_vcu_jurisdiction AS
          SELECT "State_Abbr", "State_Abbr" || '_' || n AS canonical_geo_id
          FROM dim_state, range(1, 3) c(n);
        CREATE TABLE places AS SELECT "Year", "State_Abbr", county_fips_2022, county_name
          FROM range(2010, 2026, 2) y("Year"), dim_county_2022;
        CREATE TABLE {MAIL} AS SELECT *, 1000 AS eavs_mail_trans_tot, 900 AS eavs_mail_ret,
          880 AS eavs_mail_count, 18 AS eavs_mail_rej_tot, 0.02 AS eavs_mail_rejection_rate,
          false AS is_partial_county_reporting, 'election_day' AS lif_mail_receipt_deadline_kind FROM places;
        CREATE TABLE {LISTS} AS SELECT *, 9000 AS eavs_regist_tot, 8000 AS eavs_regist_actv,
          630 AS eavs_remov_tot, 700 AS eavs_confnotc_tot, 0.07 AS eavs_purge_rate_tot,
          false AS is_partial_county_reporting FROM places;
        CREATE TABLE {VOTERS} AS SELECT *, 8000 AS eavs_regist_actv, 6000 AS eavs_turnout_tot, 4000 AS eavs_turnout_ed, 1200 AS eavs_turnout_ev,
          800 AS eavs_turnout_mail, 100 AS eavs_pworker_tot FROM places;
        CREATE TABLE {TOWNS} AS SELECT "Year", dim_vcu_jurisdiction.*, 100 AS eavs_pworker_tot
          FROM range(2010, 2026, 2) y("Year"), dim_vcu_jurisdiction;
        -- This one shares no column with another.
        CREATE TABLE {FUNNEL} AS SELECT "Year", "State_Abbr", county_fips_2022,
          "Year" || '_general' AS election_id, 1000 AS stage_3_mailed FROM places;
        CREATE TABLE {SHOCKS} AS SELECT places.*, eavs_regist_actv AS eavs_active_voters_2020,
          eavs_regist_actv AS eavs_active_voters_2024, eavs_turnout_tot AS eavs_turnout_tot_2024,
          eavs_turnout_ed AS eavs_turnout_ed_2024, eavs_turnout_ev AS eavs_turnout_ev_2024,
          eavs_pworker_tot AS eavs_pworker_tot_2024
          FROM places JOIN {VOTERS} USING ("Year", county_fips_2022) WHERE "Year" = 2024;
        CREATE TABLE {BUDGETS} AS SELECT *, 'a_source' AS source_system, 5 AS election_spend_operating_usd,
          1 AS eavs_active_voters FROM places;
        CREATE TABLE checked_answers (rule VARCHAR, "table" VARCHAR, years VARCHAR,
          state_abbr VARCHAR, item VARCHAR);
    """)
    for reason in reasons:
        con.execute("INSERT INTO checked_answers VALUES (?, ?, ?, ?, ?)", reason)
    con.execute(change)

    def columns(table: str) -> list[dict]:
        found = {row[0] for row in con.execute(f"DESCRIBE {table}").fetchall()}
        return [column for column in answers.contract_columns(table) if column["name"] in found]

    datasets, files = [], {}
    for name in [*SMALL, "checked_answers", "numbers_by_state", "values_by_place"]:
        files[name] = folder / f"{name}.parquet"
        properties = columns(name) if name in SMALL else []
        datasets.append(
            {"name": name, "alias": name, "properties": properties, "quality": row_rules(name)}
        )
    for name in [*SMALL, "checked_answers"]:
        con.execute(f"COPY {name} TO '{files[name]}' (FORMAT parquet)")
    described = {name: columns(name) for name in SMALL}
    with monkeypatch.context() as patch:
        patch.setattr(answers, "CONTRACTS", described)
        patch.setattr(answers, "contract_columns", described.get)
        answers.write_check_tables(con, folder)
    report = evaluate_catalog_quality(
        {"datasets": datasets}, parquet_map=files, include_join_metrics=False
    )
    assert not report["unmapped_count"]
    return {f"{v['alias']}.{v['rule_id']}": v["observed"] for v in report["violations"]}


def test_steady_tables_break_no_rule(tmp_path, monkeypatch):
    assert broken_rules(tmp_path, monkeypatch) == {}


STATE = """WHERE "Year" = 2016 AND "State_Abbr" = 'WY'"""
COUNTY = """WHERE "Year" = 2016 AND county_fips_2022 = '12001'"""
NEWEST = STATE.replace("2016", "2024")
# A mistake, the rule that finds it, and the table, year and item that a reason would name.
ANSWERED = [
    (f"DELETE FROM {MAIL} {STATE}", "numbers_by_state.every_state_and_year", MAIL, 2016, "all"),
    (f"DELETE FROM {TOWNS} {STATE}", f"{TOWNS}.every_state_and_year", TOWNS, 2016, "all"),
    (f"DELETE FROM {VOTERS} {COUNTY}", "values_by_place.every_county", VOTERS, 2016, "12001"),
    (f"DELETE FROM {FUNNEL} {COUNTY}", "values_by_place.every_county", FUNNEL, 2016, "12001"),
    (
        f"DELETE FROM {TOWNS} {NEWEST} AND canonical_geo_id = 'WY_1'",
        "values_by_place.places_still_there",
        TOWNS,
        2024,
        "WY_1",
    ),
    (
        f"UPDATE {VOTERS} SET eavs_turnout_tot = 0 {STATE}",
        "numbers_by_state.state_total_fits",
        VOTERS,
        2016,
        "eavs_turnout_tot",
    ),
    (
        f"UPDATE {LISTS} SET eavs_confnotc_tot = 9000 {STATE}",
        "numbers_by_state.state_total_fits",
        LISTS,
        2016,
        "eavs_confnotc_tot",
    ),
    (
        f"UPDATE {MAIL} SET eavs_mail_count = 8800 {NEWEST} AND county_fips_2022 = '12001'",
        "numbers_by_state.not_far_above_before",
        MAIL,
        2024,
        "eavs_mail_count",
    ),
    (
        f"UPDATE {LISTS} SET eavs_confnotc_tot = NULL {NEWEST}",
        "numbers_by_state.numbers_still_there",
        LISTS,
        2024,
        "eavs_confnotc_tot",
    ),
    (
        f"""UPDATE {VOTERS} SET eavs_pworker_tot = 7 {NEWEST} AND county_fips_2022 = '12001';
        UPDATE {SHOCKS} SET eavs_pworker_tot_2024 = 7 WHERE county_fips_2022 = '12001'""",
        "values_by_place.place_fits_its_past",
        VOTERS,
        2024,
        "12001",
    ),
    (
        f"""UPDATE {VOTERS} SET eavs_pworker_tot = 9000;
        UPDATE {VOTERS} SET eavs_pworker_tot = NULL {NEWEST} AND county_fips_2022 = '12001';
        UPDATE {SHOCKS} SET eavs_pworker_tot_2024 = nullif(9000, CASE county_fips_2022 WHEN '12001' THEN 9000 END)""",
        "values_by_place.place_fits_its_past",
        VOTERS,
        2024,
        "12001",
    ),
    (
        f"UPDATE {LISTS} SET eavs_regist_actv = 8001 {COUNTY}",
        "values_by_place.same_in_every_table",
        LISTS,
        2016,
        "eavs_regist_actv",
    ),
    (
        f"UPDATE {MAIL} SET eavs_mail_rej_tot = 540, eavs_mail_rejection_rate = 0.6 {COUNTY}",
        f"{MAIL}.mail_rejections_fit",
        MAIL,
        2016,
        "12001",
    ),
    (
        f"UPDATE {LISTS} SET eavs_remov_tot = 6300, eavs_purge_rate_tot = 0.7 {COUNTY}",
        f"{LISTS}.removals_fit",
        LISTS,
        2016,
        "12001",
    ),
]


@pytest.mark.parametrize(("change", "rule", "table", "year", "item"), ANSWERED)
def test_each_mistake_is_found_until_it_is_answered(
    tmp_path, monkeypatch, change, rule, table, year, item
):
    assert broken_rules(tmp_path, monkeypatch, change) == {rule: 1}
    right = (table, str(year), "WY", item)
    name = rule.split(".")[1]
    assert broken_rules(tmp_path, monkeypatch, change, [(name, *right)]) == {}
    others = enumerate(["other", "2018", "AL", "other"])
    wrong = [(name, *right[:i], other, *right[i + 1 :]) for i, other in others]
    assert broken_rules(tmp_path, monkeypatch, change, wrong) == {rule: 1}


@pytest.mark.parametrize(
    ("change", "rules"),
    [
        (
            f'DELETE FROM {LISTS} WHERE "Year" = 2024',
            {"numbers_by_state.same_newest_year": 1},
        ),
        (
            f"UPDATE {MAIL} SET eavs_mail_rejection_rate = 0.2 {COUNTY}",
            {f"{MAIL}.eavs_mail_rejection_rate:fits_counts": 1},
        ),
        (
            f"UPDATE {MAIL} SET lif_mail_receipt_deadline_kind = 'Election Day' {COUNTY}",
            {f"{MAIL}.lif_mail_receipt_deadline_kind:known": 1},
        ),
        (
            f"UPDATE {VOTERS} SET county_fips_2022 = '1200' {COUNTY}",
            {
                f"{VOTERS}.county_fips_2022:pattern": 1,
                "values_by_place.every_county": 1,
            },
        ),
        (
            f"UPDATE {TOWNS} SET canonical_geo_id = 'WY_3' {STATE} AND canonical_geo_id = 'WY_1'",
            {f"{TOWNS}.fits_dim_vcu_jurisdiction": 1},
        ),
        (
            "DELETE FROM dim_vcu_jurisdiction WHERE \"State_Abbr\" = 'WY'",
            {"dim_vcu_jurisdiction.every_state": 1, f"{TOWNS}.fits_dim_vcu_jurisdiction": 16},
        ),
        (
            "UPDATE dim_county_2020 SET state_fips = '01' WHERE county_fips_2020 = '12001'",
            {"dim_county_2020.fits_dim_state": 1},
        ),
        (
            "UPDATE bridge_county_2020_2022 SET \"State_Abbr\" = 'AL' WHERE county_fips_2022 = '12001'",
            {"bridge_county_2020_2022.state_fits": 1},
        ),
        (
            "DELETE FROM bridge_county_2020_2022 WHERE county_fips_2022 = '12001'",
            {
                "bridge_county_2020_2022.fits_dim_county_2020": 1,
                "bridge_county_2020_2022.fits_dim_county_2022": 1,
            },
        ),
        (
            "INSERT INTO dim_cd_119 VALUES ('WY', '12', '02', '1202', '1202')",
            {"dim_cd_119.seats_unchanged": 1},
        ),
        (
            "UPDATE dim_cd_119 SET cd_code = '02' WHERE state_fips = '12'",
            {"dim_cd_119.fits_dim_state": 2},
        ),
        (
            f"UPDATE {SHOCKS} SET eavs_turnout_tot_2024 = 600 WHERE county_fips_2022 = '12001'",
            {f"{SHOCKS}.fits_mart_4": 1},
        ),
    ],
)
def test_a_mistake_that_no_reason_allows_is_found(tmp_path, monkeypatch, change, rules):
    assert broken_rules(tmp_path, monkeypatch, change) == rules


def test_a_doubled_total_is_a_real_change(tmp_path, monkeypatch):
    change = f"UPDATE {VOTERS} SET eavs_turnout_mail = 1600 {STATE}"
    assert broken_rules(tmp_path, monkeypatch, change) == {}


def test_every_contract_is_listed_and_describes_its_columns():
    listed = json.loads((HERE.parent / "answers.ddk.json").read_text())["artifacts"].values()
    assert {Path(artifact["path"]).stem for artifact in listed} == CONTRACTS.keys()
    assert CONTRACTS.keys() - answers.CONTRACTS.keys() == {
        "checked_answers",
        "numbers_by_state",
        "values_by_place",
    }
    for name in answers.CONTRACTS:
        for column in answers.contract_columns(name):
            assert column["description"] and column["physicalType"], (name, column["name"])


def test_each_answer_names_a_table_and_rule_and_gives_a_reason():
    rules = {rule["id"] for table in CONTRACTS for rule in row_rules(table)}
    with answers.REASONS.open() as file:
        for answer in csv.DictReader(file):
            assert answer["rule"] in rules and answer["reason"].endswith("."), answer
            assert set(answer["table"].split()) <= answers.CONTRACTS.keys() | {"all"}, answer
            assert all(answer[column].split() for column in answers.REASON_LISTS), answer


def test_each_reason_names_a_column_or_place_in_its_table():
    reasons = answers.given_reasons()
    columns = {t: {c["name"] for c in answers.contract_columns(t)} for t in reasons.table.unique()}
    place_rules = {
        "every_county",
        "places_still_there",
        "place_fits_its_past",
        "mail_rejections_fit",
        "removals_fit",
    }
    # SQLite uses the same column names as DocSpec for the VALUES in dim_state.
    states = answers.TABLES["dim_state"].read_text(encoding="utf-8")
    with closing(sqlite3.connect(":memory:")) as con:
        fips = dict(con.execute(f'SELECT "State_Abbr", state_fips FROM ({states})'))
    for row in reasons.itertuples():
        if row.item == "all":
            continue
        if row.rule not in place_rules:
            assert row.item in columns[row.table], row
            continue
        place = next(name for name in answers.PLACES if name in columns[row.table])
        if place in {"cd_geoid", "county_fips_2022"}:
            assert row.item.startswith(fips[row.state_abbr]), row
            assert len(row.item) == (4 if place == "cd_geoid" else 5), row
        elif place == "State_Abbr":
            assert row.item == row.state_abbr, row
        elif place == "FIPSCode":
            assert row.item.isdecimal(), row
        elif place == "canonical_geo_id" and row.state_abbr == "WI":
            assert row.item.startswith("WI_"), row


@pytest.mark.parametrize(("m6_used", "m6_unused"), [("b", "a"), ("a", "b")])
def test_unused_reasons_finds_crossed_pairs_on_the_same_line(tmp_path, m6_used, m6_unused):
    path = tmp_path / "checked_answers.csv"
    path.write_text(
        "rule,table,years,state_abbr,item,reason\nmissing,m2 m6,2024,CT,a b,Checked.\n",
        encoding="utf-8",
    )
    rows = f"""SELECT * FROM (VALUES ('m2', 2024, 'CT', 'a'), ('m6', 2024, 'CT', '{m6_used}'))
              AS t ("table", "Year", "State_Abbr", item)"""
    other = """SELECT 'm2' AS "table", 2024 AS "Year", 'CT' AS "State_Abbr", 'b' AS item"""
    with duckdb.connect() as con:
        got = answers.unused_reasons(
            con, [("missing", rows), ("other", other)], reasons=answers.given_reasons(path)
        )
    assert got == [
        "checked_answers.csv line 2: nothing needs missing m2 2024 CT b",
        f"checked_answers.csv line 2: nothing needs missing m6 2024 CT {m6_unused}",
    ]


def test_unused_reasons_warns_once_per_line_for_repeated_tokens(tmp_path):
    path = tmp_path / "checked_answers.csv"
    path.write_text(
        "rule,table,years,state_abbr,item,reason\n"
        "missing,m2,2024,CT,a b b,Checked.\n"
        "missing,m2 m6,2024,CT,a b b,Checked.\n",
        encoding="utf-8",
    )
    rows = """SELECT *, 2024 AS "Year", 'CT' AS "State_Abbr"
              FROM (VALUES ('m2', 'a'), ('m6', 'a'), ('m6', 'b')) AS t ("table", item)"""
    with duckdb.connect() as con:
        got = answers.unused_reasons(con, [("missing", rows)], reasons=answers.given_reasons(path))
    assert got == [
        "checked_answers.csv line 2: nothing needs b in item",
        "checked_answers.csv line 3: nothing needs missing m2 2024 CT b",
    ]


def test_unused_reasons_matches_wildcards_and_each_listed_year(tmp_path):
    path = tmp_path / "checked_answers.csv"
    path.write_text(
        "rule,table,years,state_abbr,item,reason\n"
        "missing,m2,all,HI,all,Checked.\n"
        "missing,m6,2020 2022 2024,all,b,Checked.\n",
        encoding="utf-8",
    )
    rows = """SELECT * FROM (VALUES ('m2', 2024, 'HI', 'a'), ('m6', 2020, 'CT', 'b'),
              ('m6', 2022, 'MI', 'b'), ('m6', 2024, 'AL', 'b'))
              AS t ("table", "Year", "State_Abbr", item)"""
    reasons = answers.given_reasons(path)
    with duckdb.connect() as con:
        assert answers.unused_reasons(con, [("missing", rows)], reasons=reasons) == []
        fewer = rows + ' WHERE "Year" <> 2022'
        assert answers.unused_reasons(con, [("missing", fewer)], reasons=reasons) == [
            "checked_answers.csv line 3: nothing needs 2022 in years"
        ]


STATE_TABLE, COUNTY_TABLE = "mart_1_turnout_residual_votes", "mart_4_polling_access_voter_exp"
ROWS = f"""CREATE TABLE numbers_by_state AS SELECT * FROM (VALUES
  ('{STATE_TABLE}', 2020, 'OH', 'eavs_turnout_tot', 1, 5900.0), ('{STATE_TABLE}', 2024, 'OH', 'eavs_turnout_tot', 1, 6000.0),
  ('{COUNTY_TABLE}', 2020, 'OH', 'eavs_turnout_tot', 88, 5900.0::DOUBLE), ('{COUNTY_TABLE}', 2024, 'OH', 'eavs_turnout_tot', 88, 5800.0))
  AS t ("table", "Year", "State_Abbr", item, filled, total)"""
COUNTY_2024 = f"""WHERE "table" = '{COUNTY_TABLE}' AND "Year" = 2024"""


@pytest.mark.parametrize(
    ("change", "found"),
    [
        ("UPDATE numbers_by_state SET total = total", []),
        (f"UPDATE numbers_by_state SET total = 5900 {COUNTY_2024}", ["not_an_earlier_year"]),
        (f"UPDATE numbers_by_state SET total = 12000 {COUNTY_2024}", ["counties_fit_state"]),
        (f"UPDATE numbers_by_state SET total = 1800 {COUNTY_2024}", ["counties_fit_state"]),
        # As when Milwaukee was in no county.
        (f"UPDATE numbers_by_state SET total = 5300 {COUNTY_2024}", ["counties_fit_state"]),
        # The state table with the number of poll workers is checked as well.
        (
            f"""UPDATE numbers_by_state SET item = 'eavs_pworker_tot';
            UPDATE numbers_by_state SET "table" = 'mart_5_tech_audits_certification' WHERE filled = 1;
            UPDATE numbers_by_state SET total = 5300 {COUNTY_2024}""",
            ["counties_fit_state"],
        ),
        # A state's own total counts one number, so only a large one is no coincidence.
        (
            "UPDATE numbers_by_state SET total = 600000 WHERE filled = 1",
            ["not_an_earlier_year", "counties_fit_state"],
        ),
    ],
)
def test_totals_fit_other_years_and_tables(change, found):
    con = duckdb.connect()
    con.execute(ROWS)
    con.execute(
        "CREATE TABLE checked_answers AS SELECT '' AS rule, '' AS \"table\", '' AS years, '' AS state_abbr, '' AS item"
    )
    con.execute(change)
    rules = json.loads((answers.HERE / "contracts" / "numbers_by_state.json").read_text())
    rules = {rule["id"]: row_rule(rule)["rows"] for rule in rules["schema"][0]["quality"]}
    names = ("not_an_earlier_year", "counties_fit_state")
    rows = {n: con.sql(rules[n].replace("${object}", "numbers_by_state")).fetchall() for n in names}
    assert [name for name in names if rows[name]] == found


@pytest.mark.parametrize(
    ("rule_id", "latest"), [("not_far_above_before", 1000), ("numbers_still_there", None)]
)
def test_mart5_archive_coverage_can_change_without_exempting_survey_counts(
    tmp_path: Path, rule_id: str, latest: int | None
) -> None:
    name = "mart_5_tech_audits_certification"
    with duckdb.connect() as con:
        con.execute(
            f"""
            CREATE TABLE {name} AS
            SELECT "Year", 'MN' AS "State_Abbr", n AS eavs_pworker_tot,
                   n AS silver_official_audit_pdf_count, n AS silver_official_canvass_pdf_count,
                   n AS silver_official_cvr_jurisdiction_count,
                   CASE WHEN n IS NOT NULL THEN (n > 0) END AS has_silver_official_cvr
            FROM (VALUES (2020, 1), (2022, 2), (2024, ?)) t("Year", n)
        """,
            [latest],
        )
        measures = con.table(name).columns
        columns = [c for c in answers.contract_columns(name) if c["name"] in measures]
        answers.write_check_tables(con, tmp_path, tables={name: columns})
        con.read_parquet(str(tmp_path / "numbers_by_state.parquet")).create_view("numbers_by_state")
        con.execute("""CREATE TABLE checked_answers (
            rule VARCHAR, "table" VARCHAR, years VARCHAR, state_abbr VARCHAR, item VARCHAR)""")
        [rule] = [r for r in row_rules("numbers_by_state") if r["id"] == rule_id]
        rows = row_rule(rule)["rows"].replace("${object}", "numbers_by_state")
        assert con.sql(f"SELECT item FROM ({rows})").fetchall() == [("eavs_pworker_tot",)]


@pytest.mark.parametrize(("times", "found"), [(1, 0), (0.001, 1), (100, 1)])
def test_a_state_that_files_in_thousands_is_found(times, found):
    con = duckdb.connect()
    con.execute(f"""CREATE TABLE budgets AS SELECT 'x' AS source_system, state AS "State_Abbr",
        10.0 * CASE state WHEN 'NY' THEN {times} ELSE 1 END * 5000 AS election_spend_operating_usd,
        5000 AS eavs_active_voters FROM (VALUES ('CA'), ('FL'), ('NY')) s(state), range(3)""")
    contract = json.loads(answers.CONTRACTS["county_election_budgets_harmonized"].read_text())
    [rule] = [
        r for r in contract["schema"][0]["quality"] if r["id"] == "spending_fits_other_states"
    ]
    assert con.execute(rule["query"].replace("${object}", "budgets")).fetchone() == (found,)


def test_a_reason_covers_only_what_was_checked():
    # `all` is for a list that has no such places or years. It would hide any later wrong number.
    lists = {"every_state_and_year": {"years", "item"}, "every_county": {"item"}}
    lists["numbers_still_there"] = {"state_abbr"}
    for reason in csv.DictReader(answers.REASONS.open()):
        wide = {column for column in answers.REASON_LISTS if "all" in reason[column].split()}
        assert wide <= lists.get(reason["rule"], set()), reason
    whole_rows = {"ROWS", "GROUP-LOST", "KEY-LOST", "KEY-NEW"}
    for table, changes in json.loads((answers.ROOT / "expected_changes.json").read_text()).items():
        for change in changes["accept"]:
            kind = change["rule"].removeprefix("IMPACT-DATA-")
            assert change.get("column") or kind in whole_rows, (table, change)


def test_no_two_answers_excuse_the_same_number():
    reasons = answers.given_reasons()
    twice = reasons[reasons.duplicated(["rule", *answers.REASON_LISTS], keep=False)]
    assert twice.empty, twice["line"].tolist()


def test_new_2026_companions_do_not_break_eavs_newest_year_or_county_rules(tmp_path):
    """2026 non-EAVS tables pass check-table rules while EAVS marts stay pinned to 2024."""
    con = duckdb.connect(config={"threads": 1})
    states = ["AL", "CA", "FL", "GA", "ME", "NV", "NY", "OH", "PA", "TX", "UT", "WA"]
    territories = ["AS", "GU", "MP", "PR", "VI"]
    all_places = states + territories
    values_sql = ", ".join(f"('{s}')" for s in all_places)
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
    """)
    table_names = [
        "mart_1_turnout_residual_votes",
        "state_election_legislation",
        "federal_voting_judges_summary",
        "me_absentee_panel_cohorts",
        "ut_nvra_panel_cohorts",
        "nv_washoe_mail_cure_transit",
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
