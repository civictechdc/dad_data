"""Tests for federal election-cycle vendor payments, segregation invariants, and plain wording."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
import publish

TABLES = answers.HERE / "tables"
CONTRACTS = answers.HERE / "contracts"
ANALYST_JARGON = re.compile(r"UOCAVA|state-year|NULL|jurisdiction-level|quarantine|denominator")
VENDOR_COLUMNS = (
    "vendor_contract_usd",
    "vendor_ceiling_award_usd",
    "vendor_canonical_count",
    "chicago_boec_vendor_cash_usd",
)

_PAYMENT_COLS = (
    "Year",
    "county_fips_2022",
    "payer",
    "company",
    "vendor_name",
    "amount_kind",
    "amount",
)
SAMPLE_PAYMENTS: list[dict[str, object]] = [
    dict(zip(_PAYMENT_COLS, row, strict=True))
    for row in [
        # Odd + even paid cash in SF (06075): 2021 + 2022 -> 2022 ($150); 2023 + 2024 -> 2024 ($340).
        (2021, "06075", "San Francisco", "ES&S", "ELECTION SYSTEMS & SOFTWARE", "paid", 50.0),
        (2022, "06075", "San Francisco", "ES&S", "ESS LLC", "paid", 100.0),
        (2023, "06075", "San Francisco", "ES&S", "ES&S", "paid", 120.0),
        (2024, "06075", "San Francisco", "ES&S", "ES&S", "paid", 180.0),
        (2024, "06075", "San Francisco", "Hart", "HART INTERCIVIC", "paid", 40.0),
        # Cook County (17031): county cash, odd+even limits, Chicago BoEC cash + planted limit.
        (2023, "17031", "Cook County", "ES&S", "ES&S", "paid", 250.0),
        (2023, "17031", "Cook County", "Dominion", "DOMINION VOTING", "contract limit", 1000.0),
        (2024, "17031", "Cook County", "Dominion", "DOMINION VOTING", "contract limit", 500.0),
        (2023, "17031", "Chicago", "ES&S", "ES&S", "paid", 75.0),
        (2024, "17031", "Chicago", "ES&S", "ES&S", "paid", 125.0),
        (2024, "17031", "Chicago", "ES&S", "ES&S", "contract limit", 900.0),
        # Retroactive Liberty Vote rename on calendar 2023/2024 must NOT trip >= 2025 flag;
        # calendar 2025 Liberty Vote rolls into cycle 2026 and trips it; Dominion in 2025 stays False.
        (2023, "08031", "Denver", "Dominion", "Liberty Vote LLC", "paid", 10.0),
        (2024, "08031", "Denver", "Dominion", "LIBERTY VOTE", "paid", 20.0),
        (2025, "08031", "Denver", "Dominion", "Liberty Vote Inc", "paid", 30.0),
        (2025, "13121", "Fulton County", "Dominion", "Dominion Voting Systems", "paid", 60.0),
        # Statewide rows without county_fips_2022 (e.g. CT/DE/NJ) must stay excluded from county rows.
        (2023, None, "Delaware", "ES&S", "ES&S", "paid", 5000.0),
    ]
]


def _payments_arrow() -> pa.Table:
    schema = pa.schema(
        [
            ("Year", pa.int64()),
            ("county_fips_2022", pa.string()),
            ("payer", pa.string()),
            ("company", pa.string()),
            ("vendor_name", pa.string()),
            ("amount_kind", pa.string()),
            ("amount", pa.float64()),
        ]
    )
    return pa.Table.from_pylist(SAMPLE_PAYMENTS, schema=schema)


def _duckdb_vendor_rows() -> dict[tuple[int, str], dict[str, object]]:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(s, pat, flags) AS regexp_matches(s, '(?i)' || pat)")
    con.register("_payments", _payments_arrow())
    con.execute("CREATE TABLE election_company_payments AS SELECT * FROM _payments")
    sql = (TABLES / "election_vendor_payments.sql").read_text(encoding="utf-8")
    rel = con.execute(sql)
    cols = [desc[0] for desc in rel.description]
    return {
        (r["Year"], r["county_fips_2022"]): r
        for r in (dict(zip(cols, row, strict=True)) for row in rel.fetchall())
    }


def _load_mart6_contract() -> dict:
    return json.loads(
        (CONTRACTS / "mart_6_governance_finance_shocks.json").read_text(encoding="utf-8")
    )


def test_cycle_rollover_segregation_and_liberty_vote_calendar_gate() -> None:
    rows = _duckdb_vendor_rows()
    assert set(rows) == {
        (2022, "06075"),
        (2024, "06075"),
        (2024, "17031"),
        (2024, "08031"),
        (2026, "08031"),
        (2026, "13121"),
    }
    assert rows[(2022, "06075")] == {
        "Year": 2022,
        "county_fips_2022": "06075",
        "vendor_contract_usd": 150.0,
        "vendor_ceiling_award_usd": None,
        "vendor_canonical_count": 1,
        "chicago_boec_vendor_cash_usd": None,
        "liberty_vote_rebrand_flag": False,
    }
    assert rows[(2024, "06075")] == {
        "Year": 2024,
        "county_fips_2022": "06075",
        "vendor_contract_usd": 340.0,
        "vendor_ceiling_award_usd": None,
        "vendor_canonical_count": 2,
        "chicago_boec_vendor_cash_usd": None,
        "liberty_vote_rebrand_flag": False,
    }
    assert rows[(2024, "17031")] == {
        "Year": 2024,
        "county_fips_2022": "17031",
        "vendor_contract_usd": 250.0,
        "vendor_ceiling_award_usd": 2400.0,
        "vendor_canonical_count": 2,
        "chicago_boec_vendor_cash_usd": 200.0,
        "liberty_vote_rebrand_flag": False,
    }
    assert rows[(2024, "08031")]["vendor_contract_usd"] == 30.0
    assert rows[(2024, "08031")]["liberty_vote_rebrand_flag"] is False
    assert rows[(2026, "08031")]["vendor_contract_usd"] == 30.0
    assert rows[(2026, "08031")]["liberty_vote_rebrand_flag"] is True
    assert rows[(2026, "13121")]["liberty_vote_rebrand_flag"] is False


def test_mart6_join_preserves_all_odd_year_dollars_and_passes_temporal_gate() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(s, pat, flags) AS regexp_matches(s, '(?i)' || pat)")
    con.execute("CREATE MACRO share(a, b) AS CASE WHEN b > 0 THEN a / b END")
    con.execute("CREATE MACRO county_completeness(s, p) AS 'complete'")
    con.execute("CREATE MACRO make_array(a, b, c, d) AS list_value(a, b, c, d)")
    con.execute("CREATE MACRO array_has_any(arr, vals) AS list_has_any(arr, vals)")
    con.register("_payments", _payments_arrow())
    con.execute("CREATE TABLE election_company_payments AS SELECT * FROM _payments")
    con.execute(
        "CREATE VIEW election_vendor_payments AS "
        + (TABLES / "election_vendor_payments.sql").read_text(encoding="utf-8")
    )
    con.execute("""
        CREATE TABLE county_totals AS
        SELECT * FROM (VALUES
            (2022, 'CA', '06075', 1000.0, true, 0.0, CAST([] AS VARCHAR[]), 0.0),
            (2024, 'CA', '06075', 1000.0, true, 0.0, CAST([] AS VARCHAR[]), 0.0),
            (2024, 'IL', '17031', 1000.0, true, 0.0, CAST([] AS VARCHAR[]), 0.0),
            (2024, 'CO', '08031', 1000.0, true, 0.0, CAST([] AS VARCHAR[]), 0.0)
        ) t("Year", "State_Abbr", county_fips_2022, eavs_regist_tot,
            is_headline_comparable, excluded_share, partly, dropped_muni_voter_share);
        CREATE TABLE election_costs_study ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE election_budgets ("Year" INT, county_fips_2022 VARCHAR, election_spend_total_usd DOUBLE);
        CREATE TABLE ctcl_grants ("Year" INT, county_fips_2022 VARCHAR, grant_amount_usd DOUBLE, grant_amount_per_capita DOUBLE, received_ctcl_grant BOOLEAN);
        CREATE TABLE hava_usaspending ("Year" INT, "State_Abbr" VARCHAR, award_count BIGINT, total_award_amount DOUBLE, covid_cares_amount DOUBLE);
        CREATE TABLE ca_sco ("Year" INT, county_fips_2022 VARCHAR, total_election_expenditure DOUBLE, expenditure_per_capita DOUBLE);
        CREATE TABLE clerks_and_contests ("Year" INT, county_fips_2022 VARCHAR);
        CREATE TABLE bpc_workforce ("Year" INT, "State_Abbr" VARCHAR, job_posting_count BIGINT, mean_salary_mean DOUBLE);
        CREATE TABLE hall_vbm (county_fips_2022 VARCHAR, vca_first_year INT);
        CREATE TABLE voteview_delegation ("Year" INT, "State_Abbr" VARCHAR, mean_nominate_dim1 DOUBLE, sd_nominate_dim1 DOUBLE, dem_share DOUBLE, rep_share DOUBLE);
        CREATE TABLE county_disasters ("Year" INT, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE official_survey ("Year" INT, evic_jurisdiction_size_tier VARCHAR);
        CREATE TABLE alarm_simulations ("State_Abbr" VARCHAR, n_districts BIGINT, enacted_e_dem DOUBLE, sim_e_dem_mean DOUBLE, enacted_egap DOUBLE, sim_egap_mean DOUBLE, enacted_pbias DOUBLE, sim_pbias_mean DOUBLE, enacted_county_splits DOUBLE, sim_county_splits_mean DOUBLE);
        CREATE TABLE state_campaign_money ("Year" INT, "State_Abbr" VARCHAR);
        CREATE TABLE election_grants ("Year" INT, county_fips_2022 VARCHAR);
        CREATE TABLE county_rurality ("Year" INT, county_fips_2022 VARCHAR, ers_rucc_2023 BIGINT, ers_rural_flag BOOLEAN);
    """)
    con.execute(
        "CREATE VIEW mart6_out AS "
        + (TABLES / "mart_6_governance_finance_shocks.sql").read_text(encoding="utf-8")
    )

    expected_county_paid = sum(
        float(r["amount"])
        for r in SAMPLE_PAYMENTS
        if r["Year"] <= 2024
        and r["county_fips_2022"] is not None
        and r["amount_kind"] == "paid"
        and r["payer"] != "Chicago"
    )
    expected_chicago_paid = sum(
        float(r["amount"])
        for r in SAMPLE_PAYMENTS
        if r["Year"] <= 2024
        and r["county_fips_2022"] is not None
        and r["amount_kind"] == "paid"
        and r["payer"] == "Chicago"
    )
    expected_limits = sum(
        float(r["amount"])
        for r in SAMPLE_PAYMENTS
        if r["Year"] <= 2024
        and r["county_fips_2022"] is not None
        and r["amount_kind"] == "contract limit"
    )
    actual_county_paid, actual_chicago_paid, actual_limits = con.execute(
        "SELECT sum(vendor_contract_usd), sum(chicago_boec_vendor_cash_usd), sum(vendor_ceiling_award_usd) "
        "FROM mart6_out"
    ).fetchone()
    assert actual_county_paid == expected_county_paid
    assert actual_chicago_paid == expected_chicago_paid
    assert actual_limits == expected_limits

    contract = _load_mart6_contract()
    gate = next(
        q for q in contract["schema"][0]["quality"] if q["id"] == "mart6-liberty-vote-temporal-gate"
    )
    gate_sql = gate["query"].replace("${object}", "mart6_out")
    assert con.execute(gate_sql).fetchone()[0] == gate["mustBe"]


def test_docspec_election_vendor_payments_parity(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    work = tmp_path / "work"
    work.mkdir()
    input_path = work / "election_company_payments.parquet"
    pq.write_table(_payments_arrow(), input_path)

    step, _ = answers.table_step("election_vendor_payments")
    declared = [
        {"name": "Year", "physicalType": "Int64", "primaryKey": True, "primaryKeyPosition": 1},
        {
            "name": "county_fips_2022",
            "physicalType": "Utf8",
            "primaryKey": True,
            "primaryKeyPosition": 2,
        },
        {"name": "vendor_contract_usd", "physicalType": "Float64"},
        {"name": "vendor_ceiling_award_usd", "physicalType": "Float64"},
        {"name": "vendor_canonical_count", "physicalType": "Int32"},
        {"name": "chicago_boec_vendor_cash_usd", "physicalType": "Float64"},
        {"name": "liberty_vote_rebrand_flag", "physicalType": "Boolean"},
    ]
    spec = {
        "id": "election_vendor_payments_e2e_test",
        "scratch": str(work.resolve()),
        "functions": [{"path": str(answers.ROOT / "functions")}],
        "inputs": [
            {
                "kind": "parquet",
                "name": "election_company_payments",
                "path": str(input_path.resolve()),
            }
        ],
        "steps": [step],
        "outputs": [answers.output("election_vendor_payments", work, declared)],
    }
    spec_path = work / "job.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    done = subprocess.run(
        [
            answers.DOCSPEC,
            "--limits",
            str(answers.HERE / "limits.json"),
            "job",
            "--spec",
            str(spec_path),
        ],
        check=False,
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr + done.stdout
    actual = {
        (r["Year"], r["county_fips_2022"]): r
        for r in pq.read_table(work / "election_vendor_payments.parquet").to_pylist()
    }
    assert actual == _duckdb_vendor_rows()


def test_mart6_vendor_contract_plain_words_and_wording_aligned() -> None:
    contract = _load_mart6_contract()
    plain = json.loads((answers.ROOT / "plain_words.json").read_text(encoding="utf-8"))
    wording = json.loads((answers.ROOT / "wording.json").read_text(encoding="utf-8"))

    limitations = contract["description"]["limitations"]
    assert "Year + Year % 2" in limitations
    assert "award_or_paid_usd" in limitations
    assert "CT/DE/NJ" in limitations

    props = {p["name"]: p for p in contract["schema"][0]["properties"]}
    raw_descriptions = [props[name]["description"] for name in VENDOR_COLUMNS]
    for name, raw in zip(VENDOR_COLUMNS, raw_descriptions, strict=True):
        assert "odd years roll into the next federal election" in raw, name
        assert raw in plain["texts"], f"Missing plain_words entry for {name}: {raw}"

    table = {"contract_object": "mart_6_governance_finance_shocks", "contract": contract}
    publish.use_plain_words([table], plain)
    replaced = {
        p["name"]: p.get("description") or "" for p in table["contract"]["schema"][0]["properties"]
    }
    for name, raw in zip(VENDOR_COLUMNS, raw_descriptions, strict=True):
        assert replaced[name] != raw, name
        assert not ANALYST_JARGON.search(replaced[name]), f"{name}: {replaced[name]}"
        assert not replaced[name][0].islower() and replaced[name].endswith((".", '."'))

    mart6_notes = " ".join(wording["mart_6_governance_finance_shocks"]["limitations"])
    assert "odd year" in mart6_notes.lower()
    assert "Connecticut, Delaware and New Jersey" in mart6_notes
