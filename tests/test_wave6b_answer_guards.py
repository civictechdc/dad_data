"""Exercise answer SQL in DuckDB and DocSpec with public errata and planted bad counts."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_answer_guards as guards
from test_answer_tables import answer_sql
from test_corrections import read

import answers

BUDGETS = "county_election_budgets_harmonized"
SHOCKS = "county_polling_shock_features"
STATEWIDE = {
    "MD_2006_PRE2020_REPORTING_GAPS",
    "NY_2006_PRE2020_REPORTING_GAPS",
    "WI_2006_PRE2020_REPORTING_GAPS",
    "MA_2024_PWORKER_STATUTORY_FLOOR",
    "MA_2020_MEDSL_BLANKS_IN_OTHER",
    "ME_2020_MEDSL_BLANKS_IN_OTHER",
    "CT_2006_ALL_VOTERS_ON_ELECTION_DAY",
    "ME_2006_MAIL_BALLOTS_TWICE",
    "NH_2006_ALL_VOTERS_ON_ELECTION_DAY",
}


@pytest.fixture(params=["duckdb", "docspec"])
def engine(request: pytest.FixtureRequest) -> str:
    if request.param == "docspec" and shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")
    return request.param


def _rows(columns: str, rows: list[tuple]) -> pa.Table:
    return pa.Table.from_pylist([dict(zip(columns.split(), row, strict=True)) for row in rows])


def _run(
    engine: str,
    work: Path,
    inputs: dict[str, pa.Table],
    steps: list[str],
    outputs: list[tuple[str, list[str], list[str]]],
) -> dict[str, list[dict]]:
    if engine == "docspec":
        return guards._run_docspec(
            work, inputs, [answers.table_step(name)[0] for name in steps], outputs
        )
    with duckdb.connect(config={"threads": 1}) as con:
        guards._add_macros(
            con,
            "code",
            "unless",
            "share",
            "few_answered",
            "material_blank",
            "budget_tier",
            "budget_rank",
            "mostly_zero",
            "total_of",
            "steady",
            "provisional_outcomes",
            "impossible_mail",
            "counted_as_sent",
            "mail_rejections_unsure",
        )
        guards._load_duck(con, inputs)
        for name in steps:
            con.execute(
                f"CREATE TABLE {name} AS {answer_sql(name).replace('LEFT ANTI JOIN', 'ANTI JOIN')}"
            )
        result = {}
        for name, columns, _ in outputs:
            table = con.table(name).to_arrow_table()
            if name in answers.CONTRACTS:
                assert table.column_names == columns
            result[name] = table.select(columns).to_pylist()
        return result


def _published(engine: str, work: Path, inputs: dict[str, pa.Table], name: str) -> list[dict]:
    declared = answers.contract_columns(name)
    columns = [c["name"] for c in declared]
    keys = [c["name"] for c in declared if c.get("primaryKey")]
    result = _run(engine, work, inputs, [name], [(name, columns, keys)])[name]
    assert result and len({tuple(r[k] for k in keys) for r in result}) == len(result)
    return result


def _errors(states: list[tuple], counties: list[tuple]) -> dict[str, pa.Table]:
    return {
        "state_errors": _rows(
            "Year State_Abbr turnout_error pollworker_floor pollworker_swap zero_pollworkers",
            states,
        ),
        "county_errors": _rows(
            "Year State_Abbr county_fips_2022 turnout_error registration_error pollworker_swap",
            counties,
        ),
    }


def _budgets() -> dict[str, pa.Table]:
    inputs = guards._budget_inputs()
    inputs |= _errors(
        [(2014, "CA", True, False, False, False)],
        [(2016, "NC", "37003", True, False, False), (2016, "NC", "37005", False, True, False)],
    )
    counties = {"06081": "CA", "37001": "NC", "37003": "NC", "37005": "NC", "36001": "NY"}
    inputs["dim_county_2022"] = _rows("county_fips_2022 county_name", [(f, f) for f in counties])
    inputs["county_rows"] = pa.Table.from_pylist(
        [
            {
                "Year": y,
                "State_Abbr": st,
                "county_fips_2022": f,
                "voters": 1100.0,
                "regist_actv": 1000.0,
                "turnout_tot": 800.0,
                "wrong_answer": None,
            }
            for f, st in counties.items()
            for y in range(2014, 2021, 2)
        ],
        schema=inputs["county_rows"].schema,
    )
    study, audits = [], []
    for fips, state in counties.items():
        for year in range(2013, 2021):
            capital = -3836.0 if year == 2016 and fips in {"06081", "37001", "36001"} else 1000.0
            row = {
                "Year": year,
                "State_Abbr": state,
                "county_fips_2022": fips,
                "total": 10000.0 + capital,
            }
            if state == "NY":
                audits.append(
                    row
                    | {
                        "fiscal_year": year,
                        "source_system": "ny_osc_st3",
                        "coa_scope_grade": "election_only",
                        "revenue_source": "county_general",
                        "operating": 10000.0,
                        "capital": capital,
                        "adds_up": True,
                    }
                )
            else:
                parts = (
                    {"operating_total": 10000.0, "capital_total": capital}
                    if state == "CA"
                    else {"elect_op": 10000.0, "elect_const": capital, "elect_fixed": 0.0}
                )
                study.append(row | parts)
    for name, rows in (("mohr_mit_opcap", study), ("state_audit_budgets", audits)):
        inputs[name] = pa.Table.from_pylist(rows, schema=inputs[name].schema)
    return inputs


def test_spending_windows_and_survey_denominators(engine: str, tmp_path: Path) -> None:
    result = _published(engine, tmp_path, _budgets(), BUDGETS)
    rows = {(r["county_fips_2022"], r["Year"]): r for r in result}
    assert len(rows) == len(result) == 40
    assert rows["06081", 2016]["election_spend_capital_usd"] == -3836
    for year in range(2016, 2020):
        assert rows["06081", year]["cycle4_capital_spend_usd"] == -836
        for fips in ("37001", "36001"):
            assert rows[fips, year]["cycle4_capital_spend_usd"] is None
    for fips in ("06081", "37001", "36001"):
        assert rows[fips, 2020]["cycle4_capital_spend_usd"] == 4000
    # State error in the earlier election, county error in either election of a pair.
    for fips, year in (("06081", 2016), ("37003", 2016), ("37003", 2018)):
        row = rows[fips, year]
        assert row["eavs_fed_general_ballots_4yr"] is None
        assert row["cycle4_operating_spend_per_fed_general_ballot"] is None
        assert row["cycle4_operating_spend_per_active_voter"] == 10
    for year in (2016, 2017):
        row = rows["37005", year]
        assert row["eavs_active_voters"] is None
        assert row["cycle4_total_spend_per_active_voter"] is None
        assert row["cycle4_operating_spend_per_active_voter"] is None
        assert row["eavs_denominator_anomaly_flag"] is True
        assert row["is_headline_comparable"] is False
        assert row["eavs_fed_general_ballots_4yr"] == 1600
        assert row["cycle4_operating_spend_per_fed_general_ballot"] == 25
    assert rows["37005", 2018]["is_headline_comparable"] is True
    assert rows["06081", 2018]["eavs_fed_general_ballots_4yr"] == 1600


def test_budgets_doubt_only_active_voters_out_of_line(engine: str, tmp_path: Path) -> None:
    """Los Angeles County took 1.3 million inactive voters off its list before 2024. Its active
    voters, by which we divide, hardly changed, so its spending can be compared."""
    inputs = _budgets()
    active = {
        "06081": {2014: 1000, 2016: 1000, 2018: 1000, 2020: 1200},  # the newest jumps
        "37001": {2014: 1000, 2016: 1170, 2018: 1000, 2020: 1000},  # one survey stands out
        "36001": {2014: 1000, 2016: 1000, 2018: 1200, 2020: 1250},  # growth that stays
    }
    rows = inputs["county_rows"].to_pylist()
    for row in rows:
        by_year = active.get(row["county_fips_2022"], {})
        row["regist_actv"] = float(by_year.get(row["Year"], 1000))
    inputs["county_rows"] = pa.Table.from_pylist(rows, schema=inputs["county_rows"].schema)
    odd = {
        (r["county_fips_2022"], r["Year"])
        for r in _published(engine, tmp_path, inputs, BUDGETS)
        if r["eavs_denominator_anomaly_flag"] and r["county_fips_2022"] in active
    }
    # The survey of 2016 also serves the budget of 2017.
    assert odd == {("06081", 2020), ("37001", 2016), ("37001", 2017)}


def test_los_angeles_election_costs_filed_under_recorder(engine: str, tmp_path: Path) -> None:
    inputs = _budgets()
    for name in ("county_rows", "mohr_mit_opcap", "dim_county_2022"):
        rows = [
            {k: "06037" if v == "06081" else v for k, v in row.items()}
            for row in inputs[name].to_pylist()
        ]
        inputs[name] = pa.Table.from_pylist(rows, schema=inputs[name].schema)
    rows = {
        r["Year"]: r
        for r in _published(engine, tmp_path, inputs, BUDGETS)
        if r["county_fips_2022"] == "06037"
    }
    flagged = {y for y, r in rows.items() if r["data_quality_flag"]}
    assert flagged == {2017, 2018}
    assert rows[2018]["election_spend_total_usd"] == 11000
    # Every four years that include 2017 or 2018 have no total.
    totals = {y: r["cycle4_total_spend_usd"] for y, r in rows.items()}
    assert totals[2016] is not None
    assert all(totals[y] is None for y in range(2017, 2021))


def _polling() -> dict[str, pa.Table]:
    states = {"01": "AL", "04": "AZ", "06": "CA", "08": "CO", "25": "MA"}
    counties = ["01001", "01003", "01005", "01007", "01009", "04001", "06001", "08001", "25001"]
    inputs = _errors(
        [
            (2020, "AL", True, True, True, True),
            (2024, "AZ", True, False, False, False),
            (2024, "CA", False, False, True, False),
            (2024, "CO", False, False, False, True),
            (2024, "MA", False, True, False, False),
        ],
        [
            (2024, "AL", "01003", True, False, False),
            (2020, "AL", "01005", False, True, False),
            (2024, "AL", "01007", False, True, False),
            (2024, "AL", "01009", False, False, True),
            (2020, "AL", "01001", True, False, True),
        ],
    )
    return inputs | {
        "dim_state": _rows(
            "state_fips State_Abbr is_territory", [(k, v, False) for k, v in states.items()]
        ),
        "county_polling_places": _rows(
            "Year county_fips_2022 active turnout election_day early mail modes_add_up "
            "sites early_sites precincts workers voters_per_site active_per_site",
            [
                (
                    y,
                    f,
                    active,
                    800.0,
                    400.0,
                    160.0,
                    240.0,
                    True,
                    sites,
                    3.0,
                    20.0,
                    70.0,
                    400.0 / sites,
                    active / sites,
                )
                for f in counties
                for y, active, sites in [(2020, 900.0, 10.0), (2024, 1080.0, 4.0)]
            ],
        ),
        "polling_place_moves": _rows(
            "county_fips_2022 elections latest_sites sites_closed_pct precincts_per_site_jump_pct "
            "load_jump_pct radius_jump_miles precincts_moved_share precincts_zip_changed_share",
            [("01007", 3, 5, 20.0, 10.0, 150.0, 0.5, 0.1, 0.2)],
        ),
        "ces_county": _rows(
            "Year county_fips_2022 unweighted_n effective_n vv_turnout_rate educ_ba_plus_share",
            [(2024, f, 9 if f == "01009" else 10, 8.0, 0.8, 0.4) for f in counties],
        ),
        "ces_state": _rows(
            "Year State_Abbr ces_state_vv_turnout_rate",
            [(2024, "AL", 0.2), (2024, "AZ", 0.199), (2020, "AZ", 0.5), (2024, "CO", None)],
        ),
        "cdc_svi": _rows(
            "county_fips_2022 e_totpop area_sqmi", [(f, 10000.0, 100.0) for f in counties]
        ),
        "census_commuting": _rows(
            "county_fips_2022 resident_workers workers_at_jobs_in_county jobs_to_resident_workers "
            "work_outside_county_share commute_in_share",
            [(f, 5000.0, 5000.0, 1.0, 0.25, 0.25) for f in counties],
        ),
        "jurisdictions": guards._empty(
            ints="Year", strs="eavs_row_id county_fips_2020 county_fips_2022", floats="regist_tot"
        ),
        "verified_voting_dre_audit_2024_jurisdiction": guards._empty(
            strs="eavs_row_id", bools="verifier_has_paperless_dre"
        ),
        "registry_sites": guards._empty(
            strs="county_fips_2022", ints="registry_polling_site_count"
        ),
        "election_weather": guards._empty(
            ints="Year",
            strs="county_fips_2022",
            floats="rain_mm early_rainy_share",
            bools="rainy heavy_rain freezing",
        ),
        "spae_county": guards._empty(
            ints="Year wait_valid_n",
            strs="county_fips_2022",
            floats="effective_n wait_over_30m_share",
        ),
    }


def _check_polling_counts(filed: pa.Table, result: list[dict]) -> None:
    schema = json.loads(answers.contract_path(SHOCKS).read_text())["schema"][0]
    parity = next(r["query"] for r in schema["quality"] if r["id"] == "fits_mart_4")
    parity = parity.replace("${object}", SHOCKS)
    with duckdb.connect(config={"threads": 1}) as con:
        con.register("filed", filed)
        con.register("results", pa.Table.from_pylist(result))
        con.execute(f"CREATE TABLE {SHOCKS} AS SELECT * FROM results")
        # Mart 4 carries the original counts, independent of the features calculated from them.
        con.execute("""
            CREATE VIEW mart_4_polling_access_voter_exp AS
            SELECT "Year", county_fips_2022, active AS eavs_regist_actv, turnout AS eavs_turnout_tot,
                   election_day AS eavs_turnout_ed, early AS eavs_turnout_ev, workers AS eavs_pworker_tot
            FROM filed
        """)
        assert con.execute(parity).fetchone() == (0,)
        for column in schema["properties"]:
            for rule in column.get("quality", []):
                if rule["id"].endswith(":fits_counts"):
                    sql = (
                        rule["query"]
                        .replace("${object}", SHOCKS)
                        .replace("${column}", column["name"])
                    )
                    assert con.execute(sql).fetchone() == (0,), rule["id"]
        con.execute(
            f"UPDATE {SHOCKS} SET eavs_pworker_tot_2024 = NULL WHERE county_fips_2022 = '25001'"
        )
        assert con.execute(parity).fetchone() == (1,)


def test_polling_guards_follow_the_measure_and_year(engine: str, tmp_path: Path) -> None:
    inputs = _polling()
    result = _published(engine, tmp_path, inputs, SHOCKS)
    _check_polling_counts(inputs["county_polling_places"], result)
    rows = {r["county_fips_2022"]: r for r in result}
    assert len(rows) == 9
    assert all(r["eavs_turnout_mail_2024"] == 240 for r in result)
    good = rows["01001"]
    derived = (
        "eavs_inperson_ed_share_2024",
        "eavs_early_ev_share_2024",
        "eavs_mail_share_2024",
        "inperson_ed_voters_per_site",
    )
    assert [good[c] for c in derived] == [0.5, 0.2, 0.3, 100]
    assert good["density_calibrated_site_load"] > 100
    assert good["eavs_site_load_pct_change_2020_2024"] == 200
    assert good["consolidation_load_spike_gt100pct"] is True
    for fips in ("01003", "04001"):
        assert all(rows[fips][c] is None for c in (*derived, "density_calibrated_site_load"))
        assert rows[fips]["eavs_site_load_pct_change_2020_2024"] == 200
    for fips in ("01005", "01007"):
        row = rows[fips]
        assert row["eavs_site_load_pct_change_2020_2024"] is None
        assert row["inperson_ed_voters_per_site"] == 100
    assert rows["01005"]["consolidation_load_spike_gt100pct"] is None
    publici = rows["01007"]
    assert publici["site_load_spike_pct"] == 150
    assert publici["consolidation_load_spike_gt100pct"] is True
    assert publici["consolidation_shock_source"] == "publici_2012_2020"
    assert good["ces_vv_turnout_rate"] == 0.8
    assert rows["01009"]["ces_vv_turnout_rate"] is None
    for fips in ("04001", "06001", "08001"):
        assert rows[fips]["ces_vv_turnout_rate"] is None
        assert rows[fips]["ces_educ_ba_plus_share"] == 0.4
        assert rows[fips]["ces_effective_n"] == 8


def test_precincts_filed_as_polling_places_are_not_closures(engine: str, tmp_path: Path) -> None:
    """Nearly all of Pennsylvania filed its precincts as polling places in 2020, and few there did in 2024."""
    inputs = _polling()
    filed = inputs["county_polling_places"].to_pylist()
    places = {
        "01001": (
            20.0,
            4.0,
        ),  # 20 precincts in both years, so only 2020 has the number of precincts.
        "01009": (4.0, 20.0),  # The same the other way around.
        "06001": (20.0, 20.0),  # Nothing changed.
        "08001": (10.0, 4.0),  # Neither number is the number of precincts.
    }
    for row in filed:
        if row["county_fips_2022"] in places:
            row["sites"] = places[row["county_fips_2022"]][row["Year"] == 2024]
            row["active_per_site"] = row["active"] / row["sites"]
    inputs["county_polling_places"] = pa.Table.from_pylist(filed)
    rows = {r["county_fips_2022"]: r for r in _published(engine, tmp_path, inputs, SHOCKS)}
    assert {f: rows[f]["eavs_pollplace_change_may_be_precincts"] for f in places} == {
        "01001": True,
        "01009": True,
        "06001": False,
        "08001": False,
    }
    for fips in ("01001", "01009"):
        row = rows[fips]
        assert row["eavs_site_load_pct_change_2020_2024"] is None
        assert row["catchment_radius_jump_miles"] is None
        assert row["consolidation_load_spike_gt100pct"] is None
        # Both numbers stay as filed.
        assert row["eavs_pollplace_ed_2020"] == places[fips][0]
        assert row["eavs_pollplace_ed_2024"] == places[fips][1]
        assert row["eavs_precinct_tot_2020"] == row["eavs_precinct_tot_2024"] == 20
    assert rows["08001"]["eavs_site_load_pct_change_2020_2024"] == 200
    assert rows["08001"]["catchment_radius_jump_miles"] > 0


def test_precincts_flag_edge_cases_and_publici_fallback(engine: str, tmp_path: Path) -> None:
    """Verify 0/NULL site guards, NULL-precinct asymmetry, non-flagged cases, and PublicI fallback."""
    inputs = _polling()
    filed = inputs["county_polling_places"].to_pylist()
    cases: dict[
        str, tuple[tuple[float | None, float | None], tuple[float | None, float | None]]
    ] = {
        "01001": ((20.0, 4.0), (20.0, 20.0)),  # Flagged + has PublicI moves row below.
        "01003": ((20.0, 15.0), (20.0, 15.0)),  # Both years equal precincts when counts differ.
        "01009": ((25.0, 20.0), (30.0, 20.0)),  # Only the smaller year equals precincts.
        "04001": ((20.0, 4.0), (20.0, None)),  # NULL precincts on smaller year -> True.
        "06001": ((20.0, 4.0), (None, 4.0)),  # NULL precincts on larger year -> False.
        "08001": ((20.0, 0.0), (20.0, 20.0)),  # 0 sites in 2024 -> None.
        "25001": ((None, 20.0), (20.0, 20.0)),  # NULL sites in 2020 -> None.
    }
    for row in filed:
        fips = row["county_fips_2022"]
        if fips in cases:
            idx = int(row["Year"] == 2024)
            sites = cases[fips][0][idx]
            row["sites"] = sites
            row["precincts"] = cases[fips][1][idx]
            row["active_per_site"] = row["active"] / sites if sites else None
            row["voters_per_site"] = row["election_day"] / sites if sites else None
    inputs["county_polling_places"] = pa.Table.from_pylist(filed)
    moves = inputs["polling_place_moves"].to_pylist()
    moves.append(
        {
            "county_fips_2022": "01001",
            "elections": 3,
            "latest_sites": 5,
            "sites_closed_pct": 20.0,
            "precincts_per_site_jump_pct": 10.0,
            "load_jump_pct": 150.0,
            "radius_jump_miles": 0.5,
            "precincts_moved_share": 0.1,
            "precincts_zip_changed_share": 0.2,
        }
    )
    inputs["polling_place_moves"] = pa.Table.from_pylist(moves)

    rows = {r["county_fips_2022"]: r for r in _published(engine, tmp_path, inputs, SHOCKS)}
    assert {f: rows[f]["eavs_pollplace_change_may_be_precincts"] for f in cases} == {
        "01001": True,
        "01003": False,
        "01009": False,
        "04001": True,
        "06001": False,
        "08001": None,
        "25001": None,
    }
    # Flagged county with PublicI retains PublicI shock metrics while EAVS comparison stays blank.
    pub = rows["01001"]
    assert pub["eavs_site_load_pct_change_2020_2024"] is None
    assert pub["site_load_spike_pct"] == 150.0
    assert pub["catchment_radius_jump_miles"] == 0.5
    assert pub["consolidation_load_spike_gt100pct"] is True
    assert pub["consolidation_shock_source"] == "publici_2012_2020"
    # Non-flagged positive-site counties keep EAVS comparison; flagged/0/NULL-site rows do not.
    for fips in ("01003", "01009", "06001"):
        assert rows[fips]["eavs_site_load_pct_change_2020_2024"] is not None
    for fips in ("04001", "08001", "25001"):
        assert rows[fips]["eavs_site_load_pct_change_2020_2024"] is None


def test_official_ballots_require_every_office_after_blanking(engine: str, tmp_path: Path) -> None:
    # Supply the post-blanking rows directly. The small office accounts for only 5% of voters.
    columns = (
        "Year State_Abbr county_fips_2022 voters regist_tot turnout_tot regist_actv "
        "filed_no_ballots filed_no_voters wrong_state wrong_state_answer drenovvpat_use epb_use"
    )
    offices = [
        (y, "AL", f, n, n, votes, n, False, False, "^other$", "^other$", 1.0, 1.0)
        for y in (2020, 2022, 2024)
        for f, n, votes in [("01001", 950.0, 570.0), ("01003", 50.0, 20.0)]
    ]
    filed = _rows(columns, offices)
    # Model wrong_row_size removing only registration, then only turnout, then neither.
    counted = filed.to_pylist()
    counted[1]["regist_tot"] = None
    counted[3]["turnout_tot"] = None
    inputs = {
        "jurisdictions": filed,
        "state_rows": pa.Table.from_pylist(counted),
        "state_unmarked_rows": pa.Table.from_pylist(counted),
        "state_rates": guards._empty(
            ints="Year",
            strs="State_Abbr",
            floats="cvap_est registration_rate turnout_rate "
            "turnout_rate_coverage_share turnout_rate_cvap turnout_rate_cvap_coverage_share active_registration_rate",
        ),
        "corrections": _rows(
            "Year State_Abbr level action columns correct_value",
            [(y, "AL", "state_total", "set", "turnout_tot", 650.0) for y in (2020, 2022, 2024)],
        ),
    }
    cols = [
        "Year",
        "turnout_tot",
        "regist_tot",
        "turnout_rate",
        "regist_coverage",
        "turnout_coverage",
    ]
    result = _run(engine, tmp_path, inputs, ["state_totals"], [("state_totals", cols, ["Year"])])
    rows = {r["Year"]: r for r in result["state_totals"]}
    assert {year: row["turnout_rate"] for year, row in rows.items()} == {
        2020: 0.6,
        2022: 0.6,
        2024: 0.65,
    }
    assert rows[2020]["regist_tot"] == 950
    for row in rows.values():
        assert row["turnout_tot"] == 650
        assert row["regist_coverage"] == row["turnout_coverage"] == 1


def test_statewide_scope_is_in_the_asset_only() -> None:
    errors = {r["erratum_id"]: r for r in read("upstream_errata.csv")}
    assert {
        eid
        for eid in STATEWIDE
        if errors[eid]["scope"] == "statewide" and not errors[eid]["places"]
    } == STATEWIDE
    assert errors["ME_2016_OVERSEAS_BY_WAY_ABOVE_ALL"]["scope"] == "multi_jurisdiction"
    assert not errors.keys() & set(re.findall(r"'([^']+)'", answer_sql("known_errors")))


def _office_inputs(work: Path) -> dict[str, pa.Table]:
    # Supply a county for each planted office so the test isolates office identity from geography.
    places = [
        ("town", 2012, "WI", "00425", "WI_00425", "55131"),
        ("board", 2006, "IL", None, "IL_BOARD_PEORIA", "17143"),
        ("township", 2010, "ME", None, "ME_NAME_BENEDICTA_TOWNSHIP", "23003"),
        ("other_year", 2024, "IL", None, "IL_BOARD_PEORIA", "17143"),
        ("fallback", 2024, "CT", "0900174190", None, "09120"),
        ("remapped", 2024, "CT", "0900174190", "CT_OTHER", "09120"),
    ]
    with duckdb.connect(config={"threads": 1}) as con:
        guards._add_macros(con)
        inputs = {}
        for name in ("upstream_errata", "corrections", "historical_places", "ct_towns"):
            path = answers.asset_file(name, work)
            con.register("asset", pq.read_table(path))
            sql = answers.source_sql(name, [("asset", pq.read_schema(path), path)])
            inputs[name] = con.sql(sql).to_arrow_table()
        schema = con.sql(answers.source_sql("timeseries", [])).to_arrow_table().schema
    inputs["timeseries"] = pa.Table.from_pylist(
        [
            {
                "eavs_row_id": key,
                "Year": y,
                "State_Abbr": st,
                "FIPSCode": fips,
                "Jurisdiction_Name": key,
                "regist_tot": 100.0,
                "turnout_tot": 60.0,
            }
            for key, y, st, fips, _, _ in places
        ],
        schema=schema,
    )
    inputs["eavs_geo_bridge"] = _rows(
        "eavs_row_id canonical_geo_id county_fips_2022 county_fips_2020 geo_resolution regist_tot_jump_flag",
        [(key, geo, county, county, "municipality", False) for key, _, _, _, geo, county in places],
    )
    inputs["split_cities"] = guards._empty(strs="place_id county_fips_2022", bools="is_main")
    return inputs


def test_county_offices_and_statewide_marks(engine: str, tmp_path: Path) -> None:
    outputs = [
        ("county_rows", ["eavs_row_id", "any_error", "registration_error"], ["eavs_row_id"]),
        (
            "office_errors",
            ["Year", "State_Abbr", "canonical_geo_id", "fips_10_digit"],
            ["Year", "State_Abbr", "canonical_geo_id"],
        ),
        (
            "state_errors",
            [
                "Year",
                "State_Abbr",
                "any_error",
                "turnout_error",
                "pollworker_floor",
                "pollworker_swap",
                "blanks_in_other",
            ],
            ["Year", "State_Abbr"],
        ),
    ]
    result = _run(
        engine,
        tmp_path,
        _office_inputs(tmp_path),
        ["known_errors", "office_errors", "jurisdictions", "county_rows", "state_errors"],
        outputs,
    )
    offices = result["county_rows"]
    assert len(offices) == 6
    assert {r["eavs_row_id"]: (r["any_error"], r["registration_error"]) for r in offices} == {
        "town": (True, False),
        "board": (True, False),
        "township": (True, False),
        "other_year": (False, False),
        "fallback": (True, True),
        "remapped": (False, False),
    }
    local = [
        (r["State_Abbr"], r["Year"], r["canonical_geo_id"])
        for r in result["office_errors"]
        if r["fips_10_digit"] is None
    ]
    assert len(local) == len(set(local)) == 488
    assert ("ME", 2016, "ME_NAME_UOCAVA_ME") in local
    states = {(r["State_Abbr"], r["Year"]): r for r in result["state_errors"]}
    assert ("ME", 2016) not in states
    assert states["PR", 2020]["any_error"] is True
    for state in ("MD", "NY", "WI"):
        assert states[state, 2006]["turnout_error"] is True
    for state in ("CT", "ME", "NH"):
        assert states[state, 2006]["any_error"] is True
    for state in ("MA", "ME"):
        assert states[state, 2020]["blanks_in_other"] is True
    for year in (2022, 2024):
        assert states["MA", year]["pollworker_floor"] is True
        assert states["MA", year]["pollworker_swap"] is True


def test_district_rates_joins_non_fips_office_errors(engine: str, tmp_path: Path) -> None:
    """Non-10-digit WI/ME office_errors (fips_10_digit IS NULL) must mask district_rates via canonical_geo_id."""
    inputs = guards._district_inputs()
    j_schema = inputs["jurisdictions"].schema
    j_template = inputs["jurisdictions"].to_pylist()[0]
    extra_towns = [
        j_template
        | {
            "State_Abbr": "WI",
            "FIPSCode": None,
            "county_fips_2022": "55087",
            "canonical_geo_id": "WI_43875",
        },
        j_template
        | {
            "State_Abbr": "WI",
            "FIPSCode": None,
            "county_fips_2022": "55087",
            "canonical_geo_id": "WI_99999",
        },
        j_template
        | {
            "State_Abbr": "ME",
            "FIPSCode": None,
            "county_fips_2022": "23003",
            "canonical_geo_id": "ME_NAME_BENEDICTA_TOWNSHIP",
        },
    ]
    inputs["jurisdictions"] = pa.concat_tables(
        [inputs["jurisdictions"], pa.Table.from_pylist(extra_towns, schema=j_schema)]
    )
    oe_schema = pa.schema(
        [
            ("Year", pa.int64()),
            ("State_Abbr", pa.string()),
            ("canonical_geo_id", pa.string()),
            ("fips_10_digit", pa.string()),
            ("registration_error", pa.bool_()),
            ("mail_swap", pa.bool_()),
            ("turnout_error", pa.bool_()),
        ]
    )
    inputs["office_errors"] = pa.Table.from_pylist(
        inputs["office_errors"].to_pylist()
        + [
            {
                "Year": 2024,
                "State_Abbr": "WI",
                "canonical_geo_id": "WI_43875",
                "fips_10_digit": None,
                "registration_error": True,
                "mail_swap": True,
                "turnout_error": True,
            },
            {
                "Year": 2024,
                "State_Abbr": "ME",
                "canonical_geo_id": "ME_NAME_BENEDICTA_TOWNSHIP",
                "fips_10_digit": None,
                "registration_error": True,
                "mail_swap": False,
                "turnout_error": False,
            },
        ],
        schema=oe_schema,
    )
    inputs["county_districts"] = pa.concat_tables(
        [
            inputs["county_districts"],
            pa.Table.from_pylist(
                [
                    {
                        "congress": 119,
                        "cd_geoid": "5501",
                        "State_Abbr": "WI",
                        "county": "55087",
                        "weight_basis": "block_vap_2020",
                        "share": 1.0,
                        "weight": 100.0,
                        "is_split": False,
                        "is_whole_state": False,
                    },
                    {
                        "congress": 119,
                        "cd_geoid": "2306",
                        "State_Abbr": "ME",
                        "county": "23003",
                        "weight_basis": "block_vap_2020",
                        "share": 1.0,
                        "weight": 100.0,
                        "is_split": False,
                        "is_whole_state": False,
                    },
                ],
                schema=inputs["county_districts"].schema,
            ),
        ]
    )
    inputs["town_districts"] = pa.concat_tables(
        [
            inputs["town_districts"],
            pa.Table.from_pylist(
                [
                    {
                        "congress": 119,
                        "Year": 2024,
                        "cd_geoid": "5501",
                        "canonical_geo_id": "WI_43875",
                        "share": 1.0,
                        "adults": 100.0,
                        "is_split": False,
                        "is_small": False,
                    },
                    {
                        "congress": 119,
                        "Year": 2024,
                        "cd_geoid": "5501",
                        "canonical_geo_id": "WI_99999",
                        "share": 1.0,
                        "adults": 100.0,
                        "is_split": False,
                        "is_small": False,
                    },
                    {
                        "congress": 119,
                        "Year": 2024,
                        "cd_geoid": "2306",
                        "canonical_geo_id": "ME_NAME_BENEDICTA_TOWNSHIP",
                        "share": 1.0,
                        "adults": 100.0,
                        "is_split": False,
                        "is_small": False,
                    },
                ],
                schema=inputs["town_districts"].schema,
            ),
        ]
    )
    dist_cols = [
        "Year",
        "congress",
        "cd_geoid",
        "metric_name",
        "answered_people_share",
        "cd_metric_point_safe",
        "cd_aggregation_grain",
    ]
    rows = _run(
        engine,
        tmp_path,
        inputs,
        ["district_rates"],
        [("district_rates", dist_cols, ["Year", "congress", "cd_geoid", "metric_name"])],
    )["district_rates"]
    by_key = {(r["cd_geoid"], r["metric_name"]): r for r in rows}
    # WI_43875 (fips_10_digit=None) is 50% of CD 5501 -> masks turnout, mail, and purge to 50% coverage.
    for metric in ("turnout_rate_registered", "mail_rejection_rate", "purge_rate"):
        assert by_key[("5501", metric)]["answered_people_share"] == pytest.approx(0.5)
        assert by_key[("5501", metric)]["cd_metric_point_safe"] is None
    assert by_key[("5501", "provisional_rejection_rate")]["answered_people_share"] == pytest.approx(
        1.0
    )
    assert by_key[("5501", "provisional_rejection_rate")]["cd_metric_point_safe"] is not None
    # ME_NAME_BENEDICTA_TOWNSHIP (fips_10_digit=None) is 100% of CD 2306 -> purge_rate suppressed cleanly.
    assert ("2306", "purge_rate") not in by_key
    assert by_key[("2306", "turnout_rate_registered")]["cd_metric_point_safe"] is not None


def test_credits_keep_their_sign_without_becoming_headline_costs(engine: str, tmp_path: Path):
    inputs = _budgets()
    inputs["dim_county_2022"] = _rows(
        "county_fips_2022 county_name", [("26001", "County"), ("06081", "County")]
    )
    inputs["state_audit_budgets"] = pa.Table.from_pylist(
        [
            {
                "Year": y,
                "fiscal_year": y,
                "State_Abbr": "MI",
                "county_fips_2022": "26001",
                "source_system": "mi_treasury_f65",
                "coa_scope_grade": "election_only",
                "tier": "county_plus_muni_twp_total",
                "revenue_source": "unsplit",
                "total": -3442.0 if y == 2016 else 5000.0,
                "adds_up": True,
            }
            for y in range(2013, 2017)
        ],
        schema=inputs["state_audit_budgets"].schema,
    )
    rows = _published(engine, tmp_path, inputs, BUDGETS)
    mi, ca = (
        next(r for r in rows if r["Year"] == 2016 and r["State_Abbr"] == st) for st in ("MI", "CA")
    )
    assert mi["election_spend_total_usd"] == -3442
    assert mi["data_quality_flag"] == "negative_net_spend"
    assert not mi["is_preferred_source"] and not mi["is_headline_comparable"]
    assert mi["cycle4_total_spend_usd"] is mi["cycle4_total_spend_per_active_voter"] is None
    assert mi["election_share_of_county_budget"] is None
    assert ca["election_spend_capital_usd"] == -3836
    assert ca["cycle4_capital_spend_usd"] == -836
    assert ca["cycle4_total_spend_usd"] == 39164
