"""Wave 1B truthfulness, materiality, atomic-swap, and dual-engine parity regression tests.

Covers Decisions A3 & A4 plus audit findings B6, B7, B10, M1, M2, M4, M7, M8, M10, M11, M12, m2.
Every critical SQL path is verified in DuckDB and (where applicable) DocSpec DataFusion.
"""

from __future__ import annotations

from pathlib import Path
import shutil

from conftest import source
import duckdb
import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import _duck_answer_sql, add_functions, answer_sql, duck_sql
from test_lists_not_adding_up import _run_lists_docspec, _run_lists_duckdb, _usable_table
from test_rates import NO_ERRORS, add_list_maintenance_tables, mail_rates, sql_of, with_counties

import answers


def _has_docspec() -> bool:
    return shutil.which(answers.DOCSPEC) is not None


def _base_survey_con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    con.execute("CREATE MACRO array_has_any(a, b) AS list_has_any(a, b)")
    con.execute("CREATE MACRO code(x) AS lower(trim(x))")
    add_functions(
        con,
        "unless",
        "share",
        "proportion",
        "reported",
        "weight",
        "partly_reported",
        "few_answered",
        "material_blank",
        "too_few",
        "county_completeness",
        "provisional_outcomes",
        "impossible_mail",
        "counted_as_sent",
        "mail_rejections_unsure",
        "prior_weight",
        "adjusted_rate",
        "wilson_bound",
        "total_of",
        "steady",
        "with_commas",
    )
    kinds = {"number": "DOUBLE", "year": "BIGINT"}
    cols = answers.SOURCES["timeseries"]["columns"].items()
    con.execute(f"""{NO_ERRORS}
        ALTER TABLE office_errors ADD COLUMN any_error BOOLEAN;
        CREATE TABLE timeseries ({", ".join(f'"{c}" {kinds.get(k, "VARCHAR")}' for c, k in cols)});
        CREATE TABLE eavs_geo_bridge (eavs_row_id VARCHAR, canonical_geo_id VARCHAR, geo_resolution VARCHAR,
          regist_tot_jump_flag BOOLEAN, county_fips_2020 VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN, total_is_off BOOLEAN);
        CREATE TABLE ct_county_shares (county_fips_2022 VARCHAR, county_fips_2020 VARCHAR, counties BIGINT);
        CREATE TABLE corrections ("Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR,
          "Jurisdiction_Name" VARCHAR, canonical_geo_id VARCHAR, level VARCHAR, cause VARCHAR,
          action VARCHAR, columns VARCHAR, correct_value DOUBLE, erratum_id VARCHAR);
        CREATE TABLE state_rates ("Year" BIGINT, "State_Abbr" VARCHAR, cvap_est DOUBLE,
          registration_rate DOUBLE, turnout_rate DOUBLE, turnout_rate_coverage_share DOUBLE,
          turnout_rate_cvap DOUBLE, turnout_rate_cvap_coverage_share DOUBLE, active_registration_rate DOUBLE);
    """)
    return con


def test_a3_mail_conservation_duckdb_and_docspec(tmp_path: Path) -> None:
    """Counted and rejected ballots may be less than 1% more than came back. From 1% on there is no mail rate."""
    cases = [
        ("12049", 2024, 1200, 979, 979, 7),  # Hardee FL: counted == returned and rejected > 0
        ("41051", 2022, 1200, 1000, 990, 19),  # OR 2022: 0.9% too many
        ("50007", 2024, 23774, 11858, 11858, 27),  # VT 2024: 0.2% too many
        ("01001", 2024, 1200, 1000, 980, 20),  # Exact boundary: counted + rejected == returned
        ("01003", 2024, 1200, 1000, 990, 20),  # 1% too many
    ]
    rates = mail_rates(cases)
    assert set(rates["01003"].values()) == {None}
    for place, returned, rejected in (("12049", 979, 7), ("41051", 1000, 19), ("50007", 11858, 27)):
        assert rates[place]["eavs_mail_rejection_rate"] == pytest.approx(rejected / returned), place
        # The ballots that were lost are a count, so one that is off by a few isn't given.
        assert rates[place]["estimated_unreturned_plus_rejected_mail"] is None, place
    assert rates["01001"]["eavs_mail_rejection_rate"] == pytest.approx(0.02)
    assert rates["01001"]["eavs_mail_return_rate"] == pytest.approx(1000 / 1200)
    assert rates["01001"]["estimated_unreturned_plus_rejected_mail"] == pytest.approx(220.0)

    if _has_docspec():
        tbl = pa.table(
            {
                "id": ["hardee", "oregon", "vermont", "exact", "one_percent"],
                "sent": [1200.0, 1200.0, 23774.0, 1200.0, 1200.0],
                "ret": [979.0, 1000.0, 11858.0, 1000.0, 1000.0],
                "cnt": [979.0, 990.0, 11858.0, 980.0, 990.0],
                "rej": [7.0, 19.0, 27.0, 20.0, 20.0],
                "tm": [979.0, 990.0, 11791.0, 980.0, 990.0],
            }
        )
        step = {
            "name": "checked",
            "sql": "SELECT id, impossible_mail(sent, ret, cnt, rej, tm) AS bad FROM mail_in",
        }
        out = _run_docspec(tmp_path, {"mail_in": tbl}, [step], [("checked", ["id", "bad"], ["id"])])
        assert {r["id"]: r["bad"] for r in out["checked"]} == {
            "hardee": False,
            "oregon": False,
            "vermont": False,
            "exact": False,
            "one_percent": True,
        }


def test_a4_b6_materiality_gated_state_and_county_totals(tmp_path: Path) -> None:
    """Decision A4/B6: blanked >1% offices withhold analytical totals; <1% exclude bad office; paired swaps survive."""
    con = _base_survey_con()
    con.execute("""
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          regist_tot, regist_actv, turnout_tot, pworker_tot, trans_tot, retrn_tot, count_tot, rej_tot, sdr_tot) VALUES
          -- FL 2024: Flagler bad pworker_tot=2024 (>1% of state sum -> withhold state pworker_tot), Broward bad count_tot (>1%)
          ('2024|FL|12035', 2024, 'FL', '1203500000', 'FLAGLER COUNTY', 100000, 95000, 70000, 2024, 500, 400, 390, 10, NULL),
          ('2024|FL|12011', 2024, 'FL', '1201100000', 'BROWARD COUNTY', 1000000, 950000, 700000, 4000, 5000, 4000, 9999, 100, NULL),
          ('2024|FL|12086', 2024, 'FL', '1208600000', 'MIAMI-DADE', 1000000, 950000, 700000, 5000, 5000, 4000, 3900, 100, NULL),
          -- IL 2024: DuPage bad sdr_tot (>1%), tiny immaterial office (<1% of both sum and voters) bad turnout_tot
          ('2024|IL|17043', 2024, 'IL', '1704300000', 'DUPAGE COUNTY', 600000, 580000, 450000, 2000, NULL, NULL, NULL, NULL, 99999),
          ('2024|IL|17031', 2024, 'IL', '1703100000', 'COOK COUNTY', 1400000, 1300000, 1000000, 6000, NULL, NULL, NULL, NULL, 50000),
          ('2024|IL|17151', 2024, 'IL', '1715100000', 'POPE COUNTY', 3000, 2800, 2000, 20, NULL, NULL, NULL, NULL, 10),
          -- CT 2024: Stratford bad regist_tot inside 09120 (>1% of county and state -> withhold county & state regist_tot)
          ('2024|CT|0900174190', 2024, 'CT', '0900174190', 'STRATFORD TOWN', 40000, 38000, 25000, NULL, NULL, NULL, NULL, NULL, NULL),
          ('2024|CT|0900108000', 2024, 'CT', '0900108000', 'BRIDGEPORT', 80000, 75000, 45000, NULL, NULL, NULL, NULL, NULL, NULL),
          -- CO 2020: verified intra-state row swap on pworker_tot (cause='rows', 2 counties) stays intact at state level
          ('2020|CO|08001', 2020, 'CO', '0800100000', 'ADAMS COUNTY', 300000, 280000, 200000, 400, NULL, NULL, NULL, NULL, NULL),
          ('2020|CO|08003', 2020, 'CO', '0800300000', 'ALAMOSA COUNTY', 10000, 9000, 7000, 50, NULL, NULL, NULL, NULL, NULL);
        INSERT INTO eavs_geo_bridge VALUES
          ('2024|FL|12035', '12035', 'county', false, '12035', '12035'),
          ('2024|FL|12011', '12011', 'county', false, '12011', '12011'),
          ('2024|FL|12086', '12086', 'county', false, '12086', '12086'),
          ('2024|IL|17043', '17043', 'county', false, '17043', '17043'),
          ('2024|IL|17031', '17031', 'county', false, '17031', '17031'),
          ('2024|IL|17151', '17151', 'county', false, '17151', '17151'),
          ('2024|CT|0900174190', '0900174190', 'municipality_single_county', false, '09001', '09120'),
          ('2024|CT|0900108000', '0900108000', 'municipality_single_county', false, '09001', '09120'),
          ('2020|CO|08001', '08001', 'county', false, '08001', '08001'),
          ('2020|CO|08003', '08003', 'county', false, '08003', '08003');
        INSERT INTO corrections VALUES
          (2024, 'FL', '1203500000', 'FLAGLER COUNTY', '12035', 'row', 'size', 'blank', 'pworker_tot', NULL, 'FL_2024_FLAGLER'),
          (2024, 'FL', '1201100000', 'BROWARD COUNTY', '12011', 'row', 'size', 'blank', 'count_tot', NULL, 'FL_2024_BROWARD'),
          (2024, 'IL', '1704300000', 'DUPAGE COUNTY', '17043', 'row', 'size', 'blank', 'sdr_tot', NULL, 'IL_2024_DUPAGE'),
          (2024, 'IL', '1715100000', 'POPE COUNTY', '17151', 'row', 'size', 'blank', 'turnout_tot', NULL, 'IL_2024_POPE_TINY'),
          (2024, 'CT', '0900174190', 'STRATFORD TOWN', '0900174190', 'row', 'size', 'blank', 'regist_tot', NULL, 'CT_2024_STRATFORD'),
          (2020, 'CO', '0800100000', 'ADAMS COUNTY', '08001', 'row', 'rows', 'blank', 'pworker_tot', NULL, 'CO_2020_SWAP'),
          (2020, 'CO', '0800300000', 'ALAMOSA COUNTY', '08003', 'row', 'rows', 'blank', 'pworker_tot', NULL, 'CO_2020_SWAP');
    """)
    for name in (
        "jurisdictions",
        "state_rows",
        "state_unmarked_rows",
        "state_totals",
        "county_rows",
        "county_totals",
    ):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")

    st = {
        (r[0], r[1]): r[2:]
        for r in con.sql(
            'SELECT "State_Abbr", "Year", turnout_tot, regist_tot FROM state_totals'
        ).fetchall()
    }
    # IL 2024 Pope County is 3,000 / 2,003,000 (0.15%) voters and 2,000 / 1,452,000 (0.14%) turnout -> immaterial: excluded cleanly!
    assert st["IL", 2024] == (1450000.0, 2003000.0)
    # CT 2024 Stratford is 33.3% of state regist_tot -> state regist_tot withheld to NULL, turnout stays 70,000.
    assert st["CT", 2024] == (70000.0, None)

    ct = {
        r[0]: r[1:]
        for r in con.sql(
            "SELECT county_fips_2022, eavs_regist_tot, eavs_turnout_tot, eavs_pworker_tot FROM county_totals"
        ).fetchall()
    }
    assert ct["09120"] == (None, 70000.0, None)
    assert ct["12035"][2] is None  # Flagler pworker_tot withheld, never 2,024!
    assert (
        ct["08001"][2] is None and ct["08003"][2] is None
    )  # cross-county swap withheld at county level

    # Verify state_survey_counts.json SQL expression withholds FL pworker_tot, FL count_tot, IL sdr_tot, while keeping CO swap.
    spec = answers.HERE / "tables" / "state_survey_counts.json"
    import json

    ssc_survey_sql = json.loads(spec.read_text())["inputs"]["survey"]
    ssc_rows = {
        (r[0], r[1]): r[2:]
        for r in con.sql(
            f'SELECT "State_Abbr", "Year", sum(pworker_tot), sum(count_tot), sum(sdr_tot) FROM ({ssc_survey_sql}) GROUP BY 1, 2'
        ).fetchall()
    }
    assert ssc_rows["FL", 2024] == (
        None,
        None,
        None,
    )  # Flagler pworker & Broward count_tot withheld
    assert ssc_rows["IL", 2024][2] is None  # DuPage sdr_tot withheld
    assert ssc_rows["CO", 2020][0] == 450.0  # Intra-state CO swap preserved!

    # DocSpec DataFusion parity on state_totals & county_totals
    if _has_docspec():
        tables = {
            t: con.table(t).to_arrow_table()
            for t in (
                "timeseries",
                "eavs_geo_bridge",
                "split_cities",
                "ct_county_shares",
                "corrections",
                "state_rates",
                "office_errors",
                "county_errors",
                "state_errors",
            )
        }
        steps = [
            answers.table_step(n)[0]
            for n in (
                "jurisdictions",
                "state_rows",
                "state_unmarked_rows",
                "state_totals",
                "county_rows",
                "county_totals",
            )
        ]
        out = _run_docspec(
            tmp_path,
            tables,
            steps,
            [
                (
                    "state_totals",
                    ["Year", "State_Abbr", "turnout_tot", "regist_tot"],
                    ["Year", "State_Abbr"],
                ),
                (
                    "county_totals",
                    ["Year", "county_fips_2022", "eavs_regist_tot", "eavs_pworker_tot"],
                    ["Year", "county_fips_2022"],
                ),
            ],
        )
        ds_st = {
            (r["State_Abbr"], r["Year"]): (r["turnout_tot"], r["regist_tot"])
            for r in out["state_totals"]
        }
        assert ds_st["IL", 2024] == (1450000.0, 2003000.0)
        assert ds_st["CT", 2024] == (70000.0, None)
        ds_ct = {
            r["county_fips_2022"]: (r["eavs_regist_tot"], r["eavs_pworker_tot"])
            for r in out["county_totals"]
        }
        assert ds_ct["09120"][0] is None
        assert ds_ct["12035"][1] is None


def test_b10_ct_planning_region_swaps_and_chittenden_vt_atomic_pair(tmp_path: Path) -> None:
    """B10: CT cross-Planning-Region towns are NOT local_swaps; VT Chittenden swap aggregates atomically."""
    con = _base_survey_con()
    con.execute("""
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          regist_tot, mail_trans_tot, mail_ret, mail_count, mail_rej_tot) VALUES
          -- CT legacy Hartford County (09003) split into 2022 Planning Regions 09110 and 09130 -> NOT intra-county!
          ('2024|CT|0900387000', 2024, 'CT', '0900387000', 'WINDSOR TOWN', 20000, 5000, 4500, 4400, 100),
          ('2024|CT|0900309000', 2024, 'CT', '0900309000', 'BRISTOL CITY', 40000, 8000, 7000, 6900, 100),
          -- VT Chittenden County (50007): Essex Town & Essex Junction swapped mail_ret/mail_count.
          -- Individually Essex Town looks impossible (mail_ret=100, mail_count=5000, mail_rej=10),
          -- while combined with Essex Junction (mail_ret=10000, mail_count=5000, mail_rej=10) + Burlington,
          -- county totals are 114,551 sent, 66,237 returned, 66,089 counted, 148 rejected -> 57.82% / 0.2234%!
          ('2024|VT|5000724175', 2024, 'VT', '5000724175', 'ESSEX TOWN', 10000, 10000, 100, 5000, 10),
          ('2024|VT|5000724400', 2024, 'VT', '5000724400', 'ESSEX JUNCTION', 10000, 10000, 10000, 5000, 10),
          ('2024|VT|5000710675', 2024, 'VT', '5000710675', 'BURLINGTON', 100000, 94551, 56137, 56009, 128),
          -- Failing combined swap pair: both halves together STILL fail mail_count + mail_rej > mail_ret -> exclude BOTH halves!
          ('2024|VT|5002700001', 2024, 'VT', '5002700001', 'TOWN A', 5000, 1000, 100, 900, 50),
          ('2024|VT|5002700002', 2024, 'VT', '5002700002', 'TOWN B', 5000, 1000, 900, 200, 50);
        INSERT INTO eavs_geo_bridge VALUES
          ('2024|CT|0900387000', '0900387000', 'municipality_single_county', false, '09003', '09110'),
          ('2024|CT|0900309000', '0900309000', 'municipality_single_county', false, '09003', '09130'),
          ('2024|VT|5000724175', '5000724175', 'municipality_single_county', false, '50007', '50007'),
          ('2024|VT|5000724400', '5000724400', 'municipality_single_county', false, '50007', '50007'),
          ('2024|VT|5000710675', '5000710675', 'municipality_single_county', false, '50007', '50007'),
          ('2024|VT|5002700001', '5002700001', 'municipality_single_county', false, '50027', '50027'),
          ('2024|VT|5002700002', '5002700002', 'municipality_single_county', false, '50027', '50027');
        INSERT INTO corrections VALUES
          (2024, 'CT', '0900387000', 'WINDSOR TOWN', '0900387000', 'row', 'rows', 'blank', 'mail_ret', NULL, 'CT_CROSS_REGION'),
          (2024, 'CT', '0900309000', 'BRISTOL CITY', '0900309000', 'row', 'rows', 'blank', 'mail_ret', NULL, 'CT_CROSS_REGION'),
          (2024, 'VT', '5000724175', 'ESSEX TOWN', '5000724175', 'row', 'rows', 'blank', 'mail_ret;mail_count', NULL, 'VT_2024_ESSEX'),
          (2024, 'VT', '5000724400', 'ESSEX JUNCTION', '5000724400', 'row', 'rows', 'blank', 'mail_ret;mail_count', NULL, 'VT_2024_ESSEX'),
          (2024, 'VT', '5002700001', 'TOWN A', '5002700001', 'row', 'rows', 'blank', 'mail_ret;mail_count', NULL, 'VT_BAD_SWAP'),
          (2024, 'VT', '5002700002', 'TOWN B', '5002700002', 'row', 'rows', 'blank', 'mail_ret;mail_count', NULL, 'VT_BAD_SWAP');
    """)
    for name in (
        "jurisdictions",
        "county_rows",
        "county_totals",
        "county_unmarked_rows",
        "county_rate_rows",
        "county_rates",
    ):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")

    j = {
        r[0]: (r[1], r[2])
        for r in con.sql(
            "SELECT eavs_row_id, wrong_answer, local_swap_id FROM jurisdictions"
        ).fetchall()
    }
    # CT cross-Planning-Region towns are NOT local_swaps!
    assert j["2024|CT|0900387000"] == ("^(mail_ret)$", None)
    assert j["2024|CT|0900309000"] == ("^(mail_ret)$", None)
    # VT Chittenden pair IS a verified local_swap!
    assert j["2024|VT|5000724175"] == (None, "VT_2024_ESSEX")
    assert j["2024|VT|5000724400"] == (None, "VT_2024_ESSEX")

    # Chittenden counts and rates agree identically: 114,551 / 66,237 / 148 -> 57.82% / 0.2234%!
    [ct_50007] = con.sql(
        "SELECT eavs_mail_trans_tot, eavs_mail_ret, eavs_mail_rej_tot FROM county_totals WHERE county_fips_2022 = '50007'"
    ).fetchall()
    assert ct_50007 == (114551.0, 66237.0, 148.0)
    cr_50007 = {
        r[0]: (r[1], r[2], r[3], r[4])
        for r in con.sql(
            "SELECT rate, part, whole, value, is_partial FROM county_rates WHERE county_fips_2022 = '50007' AND rate IN ('returned', 'rejected')"
        ).fetchall()
    }
    assert cr_50007["returned"] == (66237.0, 114551.0, pytest.approx(66237.0 / 114551.0), False)
    assert cr_50007["rejected"] == (148.0, 66237.0, pytest.approx(148.0 / 66237.0), False)

    # Failing combined swap (50027): combined 1100 + 100 > 1000 excludes BOTH halves -> rates NULL!
    cr_50027 = con.sql(
        "SELECT rate, value FROM county_rates WHERE county_fips_2022 = '50027' AND rate IN ('returned', 'rejected') ORDER BY rate"
    ).fetchall()
    assert cr_50027 == [("rejected", None), ("returned", None)]

    if _has_docspec():
        tables = {
            t: con.table(t).to_arrow_table()
            for t in (
                "timeseries",
                "eavs_geo_bridge",
                "split_cities",
                "ct_county_shares",
                "corrections",
                "office_errors",
                "county_errors",
                "state_errors",
            )
        }
        steps = [
            answers.table_step(n)[0]
            for n in (
                "jurisdictions",
                "county_rows",
                "county_unmarked_rows",
                "county_rate_rows",
                "county_rates",
            )
        ]
        out = _run_docspec(
            tmp_path,
            tables,
            steps,
            [
                (
                    "county_rates",
                    ["county_fips_2022", "rate", "part", "whole", "value"],
                    ["county_fips_2022", "rate"],
                )
            ],
        )
        ds = {
            (r["county_fips_2022"], r["rate"]): (r["part"], r["whole"], r["value"])
            for r in out["county_rates"]
        }
        assert ds["50007", "returned"] == (66237.0, 114551.0, pytest.approx(66237.0 / 114551.0))
        assert ds["50007", "rejected"] == (148.0, 66237.0, pytest.approx(148.0 / 66237.0))
        assert ds["50027", "rejected"][2] is None


def test_b7_mart2_cure_rej_reason_sum_dedup_and_lost_ballots() -> None:
    """B7-sql: cure_rej > rej_tot and reason-sum > rej_tot withhold rates; cure aliases match; rej-only blank blocked."""
    offices = [
        # Clean county
        {
            "county_fips_2022": "01001",
            "voters": 10000,
            "mail_trans_tot": 1200,
            "mail_ret": 1000,
            "mail_count": 900,
            "mail_rej_tot": 100,
            "mail_rej_late": 40,
            "mail_rej_novotersign": 30,
            "mail_rej_nomatchsign": 20,
            "mail_cure_tot": 80,
            "mail_cure_count": 50,
            "mail_cure_rej": 30,
        },
        # Contradiction 1: mail_cure_rej (120) > mail_rej_tot (100)
        {
            "county_fips_2022": "01003",
            "voters": 10000,
            "mail_trans_tot": 1200,
            "mail_ret": 1000,
            "mail_count": 900,
            "mail_rej_tot": 100,
            "mail_cure_tot": 150,
            "mail_cure_count": 30,
            "mail_cure_rej": 120,
        },
        # Contradiction 2: rejection reason sum (50 + 40 + 30 = 120) > mail_rej_tot (100)
        {
            "county_fips_2022": "01005",
            "voters": 10000,
            "mail_trans_tot": 1200,
            "mail_ret": 1000,
            "mail_count": 900,
            "mail_rej_tot": 100,
            "mail_rej_late": 50,
            "mail_rej_novotersign": 40,
            "mail_rej_nomatchsign": 30,
        },
        # Partial county (2 offices, 1 misses cure): eavs_mail_cure_rate MUST equal eavs_mail_cure_success_rate
        {
            "county_fips_2022": "17031",
            "voters": 9500,
            "mail_trans_tot": 1200,
            "mail_ret": 1000,
            "mail_count": 950,
            "mail_rej_tot": 50,
            "mail_cure_tot": 40,
            "mail_cure_count": 20,
            "mail_cure_rej": 20,
        },
        {
            "county_fips_2022": "17031",
            "voters": 500,
            "mail_trans_tot": 100,
            "mail_ret": 90,
            "mail_count": 85,
            "mail_rej_tot": 5,
            "mail_cure_tot": 10,
            "mail_cure_count": None,
            "mail_cure_rej": None,
        },
        # Immaterial office (<1%) with blanked mail_rej_tot -> estimated_unreturned_plus_rejected_mail MUST stay NULL!
        {
            "county_fips_2022": "17043",
            "voters": 99500,
            "mail_trans_tot": 10000,
            "mail_ret": 9000,
            "mail_count": 8900,
            "mail_rej_tot": 100,
        },
        {
            "county_fips_2022": "17043",
            "voters": 500,
            "mail_trans_tot": 100,
            "mail_ret": 90,
            "mail_count": 85,
            "mail_rej_tot": 1,
            "wrong_answer": "^(mail_rej_tot)$",
        },
    ]
    con = with_counties(offices)
    key = '"Year" BIGINT, county_fips_2022 VARCHAR'
    con.execute(f"""
        CREATE TABLE state_survey_ratios ("Year" BIGINT, "State_Abbr" VARCHAR, mail_cure_success_rate DOUBLE,
          mail_cure_rejection_rate DOUBLE, cured_share_of_returned_mail DOUBLE, mail_cure_share_sum_exceeds_one_flag BOOLEAN);
        CREATE TABLE state_mail_ballots ({key}, state_admin_mail_source VARCHAR, state_admin_mail_channel VARCHAR,
          state_admin_mail_sent DOUBLE, state_admin_mail_returned DOUBLE, state_admin_mail_accepted DOUBLE,
          state_admin_mail_rejected DOUBLE, state_admin_mail_cured DOUBLE);
        CREATE TABLE postal_service ({key});
        CREATE TABLE mail_ballot_tracking ({key});
        CREATE TABLE usps_rto_county_exposure_2026 (county_fips_2022 VARCHAR, rto_gt50mi_res_share DOUBLE,
          res_weighted_dist_to_hub_miles DOUBLE, is_rto_gt50mi_majority_county BOOLEAN, imb_probe_sampling_stratum VARCHAR);
        CREATE TABLE law_in_force ("Year" BIGINT, "State_Abbr" VARCHAR);
    """)
    rows = {
        r["county_fips_2022"]: r
        for r in con.sql(sql_of("mart_2_mail_rejection_lost_votes")).to_arrow_table().to_pylist()
    }
    assert rows["01001"]["eavs_mail_rejection_rate"] == pytest.approx(0.1)
    assert (
        rows["01001"]["eavs_mail_cure_rate"]
        == rows["01001"]["eavs_mail_cure_success_rate"]
        == pytest.approx(50 / 80)
    )
    assert rows["01001"]["estimated_unreturned_plus_rejected_mail"] == pytest.approx(300.0)

    # 01003: cure_rej > rej_tot withholds rejection, cure, and loss-estimate rates.
    for col in (
        "eavs_mail_rejection_rate",
        "eavs_mail_cure_rate",
        "eavs_mail_cure_success_rate",
        "eavs_mail_cure_rejection_rate",
        "estimated_unreturned_plus_rejected_mail",
    ):
        assert rows["01003"][col] is None, col

    # 01005: reason sum > rej_tot withholds rejection and loss-estimate rates.
    assert rows["01005"]["eavs_mail_rejection_rate"] is None
    assert rows["01005"]["estimated_unreturned_plus_rejected_mail"] is None

    # 17031: cure aliases match identically on partial county!
    assert (
        rows["17031"]["eavs_mail_cure_rate"]
        == rows["17031"]["eavs_mail_cure_success_rate"]
        == pytest.approx(0.5)
    )

    # 17043: mail_rej_tot-only blanked office blocks estimated_unreturned_plus_rejected_mail!
    assert rows["17043"]["estimated_unreturned_plus_rejected_mail"] is None


def test_b7_mart3_confnotc_outcome_partition_withheld() -> None:
    """B7-sql: confirmation-notice outcome sum > confnotc_tot (Yates NY 106.57%) withholds all 4 shares."""
    con = with_counties(
        [
            # Clean county: 40 + 20 + 15 + 25 = 100 <= 100
            {
                "State_Abbr": "NY",
                "county_fips_2022": "36001",
                "voters": 10000,
                "confnotc_tot": 100,
                "confnotc_unret": 40,
                "confnotc_udeliv": 20,
                "confnotc_update": 15,
                "confnotc_nochange": 25,
            },
            # Yates NY style: 60 + 25 + 12 + 10 = 107 > 100 (107%)
            {
                "State_Abbr": "NY",
                "county_fips_2022": "36123",
                "voters": 10000,
                "confnotc_tot": 100,
                "confnotc_unret": 60,
                "confnotc_udeliv": 25,
                "confnotc_update": 12,
                "confnotc_nochange": 10,
            },
        ]
    )
    add_list_maintenance_tables(con)
    rows = {
        r["county_fips_2022"]: r
        for r in con.sql(sql_of("mart_3_list_maintenance_policy")).to_arrow_table().to_pylist()
    }
    assert rows["36001"]["eavs_confnotc_unreturned_share"] == pytest.approx(0.40)
    assert rows["36001"]["eavs_confnotc_nochange_share"] == pytest.approx(0.25)
    for col in (
        "eavs_confnotc_unreturned_share",
        "eavs_confnotc_undeliverable_share",
        "eavs_confnotc_update_share",
        "eavs_confnotc_nochange_share",
    ):
        assert rows["36123"][col] is None, col


def test_m10_m12_m2_district_counties_wi_errata_and_fractional_filed() -> None:
    """M10: vcu_town n_counties_total counts distinct counties; M12: WI 2012+ 55xxx00000 not whole-county; m2: Double filed_number."""
    # 1. M10: vcu_town district with 3 towns in 2 counties -> vcu_unit_count=3, n_counties_total=2.
    from test_district_spine_s2 import _build_district_rate_db

    con = _build_district_rate_db()
    con.execute("""
        INSERT INTO county_districts VALUES
          (119, '0902', 'CT', '09110', 'block_vap_2020', 0.5, 500.0, true, false),
          (119, '0902', 'CT', '09130', 'block_vap_2020', 1.0, 1000.0, false, false);
        INSERT INTO town_districts VALUES
          (2024, 119, '0900300001', '0902', 500.0, 1.0, false, false),
          (2024, 119, '0900300002', '0902', 500.0, 1.0, false, false),
          (2024, 119, '0900300003', '0902', 500.0, 1.0, false, false);
        INSERT INTO jurisdictions (
            "Year", "State_Abbr", "FIPSCode", canonical_geo_id, geo_resolution, registration_conflict,
            turnout_tot, regist_tot
        ) VALUES
          (2024, 'CT', '0900300001', '0900300001', 'municipality_single_county', false, 300.0, 500.0),
          (2024, 'CT', '0900300002', '0900300002', 'municipality_single_county', false, 400.0, 500.0),
          (2024, 'CT', '0900300003', '0900300003', 'municipality_single_county', true,  350.0, 500.0);
    """)
    [row] = con.sql(
        f"""
        SELECT cd_aggregation_grain, vcu_unit_count, n_counties_total, n_unsplit_counties, n_split_counties,
               cd_metric_weighted_est
        FROM ({sql_of("district_rates")})
        WHERE cd_geoid = '0902' AND metric_name = 'turnout_rate_registered'
        """
    ).fetchall()
    # Town 3 has registration_conflict=true -> excluded from turnout_rate_registered (700/1000 = 0.70)!
    assert row == ("vcu_town", 3, 2, 1, 1, pytest.approx(0.70))

    # 2. M12: WI 2012+ 55xxx00000 placeholder erratum stays is_whole_county=false; WI 2008 stays true.
    ke = duckdb.connect(config={"threads": 1})
    ke.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    ke.execute("CREATE MACRO code(x) AS lower(trim(x))")
    ke.execute("""
        CREATE TABLE upstream_errata (erratum_id VARCHAR, years VARCHAR, state_abbr VARCHAR, scope VARCHAR, places VARCHAR, marks VARCHAR);
        CREATE TABLE corrections (erratum_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, level VARCHAR, canonical_geo_id VARCHAR, cause VARCHAR, action VARCHAR, columns VARCHAR);
        CREATE TABLE historical_places (canonical_geo_id VARCHAR, county_fips_2022 VARCHAR, geo_resolution VARCHAR);
        CREATE TABLE eavs_geo_bridge (canonical_geo_id VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE split_cities (place_id VARCHAR, county_fips_2022 VARCHAR, is_main BOOLEAN);
        CREATE TABLE ct_towns (legacy_cousub_fips VARCHAR, planning_region_fips VARCHAR);
        INSERT INTO upstream_errata VALUES
          ('WI_2008_CO', '2008', 'WI', 'single_jurisdiction', '5502500000', 'error;turnout'),
          ('WI_2012_MUNI', '2012', 'WI', 'single_jurisdiction', '5502500000', 'error;turnout');
    """)
    got_ke = dict(
        ke.sql(
            f'SELECT "Year", is_whole_county FROM ({_duck_answer_sql("known_errors")})'
        ).fetchall()
    )
    assert got_ke == {2008: True, 2012: False}

    # 3. m2: survey_inconsistent_numbers preserves fractional 0.292 from survey_final_answers.
    sin = _base_survey_con()
    det_cols = ", ".join(f'"{c}" DOUBLE' for c in answers.SOURCES["timeseries_details"]["columns"])
    det_cols = det_cols.replace('"eavs_row_id" DOUBLE', '"eavs_row_id" VARCHAR')
    sin.execute(f"""
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", turnout_tot)
        VALUES ('2024|AL|01001', 2024, 'AL', '0100100000', 'AUTAUGA', 0);
        INSERT INTO eavs_geo_bridge VALUES ('2024|AL|01001', '01001', 'county', false, '01001', '01001');
        CREATE TABLE timeseries_details ({det_cols});
        INSERT INTO timeseries_details (eavs_row_id) VALUES ('2024|AL|01001');
        CREATE TABLE survey_offices AS SELECT 1::BIGINT AS line, '2024|AL|01001' AS eavs_row_id, 2024 AS "Year",
          'AL' AS "State_Abbr", '0100100000' AS "FIPSCode", 'AUTAUGA' AS "Jurisdiction_Name";
        CREATE TABLE survey_final_answers AS SELECT 'turnout_tot' AS question, 1::BIGINT AS line, 0.292::DOUBLE AS answer;
        CREATE TABLE upstream_errata AS SELECT 'E_FRAC' AS erratum_id, 'contradiction' AS basis, 'Fractional filed value.' AS evidence_summary;
        INSERT INTO corrections VALUES (2024, 'AL', '0100100000', 'AUTAUGA', '01001', 'row', 'size', 'blank', 'turnout_tot', NULL, 'E_FRAC');
    """)
    sin.execute(f"CREATE TABLE jurisdictions AS {sql_of('jurisdictions')}")
    import re

    sin_sql = answer_sql("survey_inconsistent_numbers").replace("make_array(", "list_value(")
    sin_sql = re.sub(
        r"named_struct\('question', ('\w+'), 'filed', ", r"{'question': \1, 'filed': ", sin_sql
    )
    sin_sql = sin_sql.replace("AS DOUBLE))", "AS DOUBLE)}").replace("* EXCEPT", "* EXCLUDE")
    [(filed,)] = sin.sql(f"SELECT filed_number FROM ({sin_sql})").fetchall()
    assert filed == pytest.approx(0.292)


def test_m1_lists_not_adding_up_endpoint_annexation_and_detail_parts(tmp_path: Path) -> None:
    """M1: endpoint annexation without turnout divergence is NOT blamed; timeseries_details parts surface; parity holds."""
    # WI Bloomfield/Wrightstown annexation: endpoint regist_tot doubles (10,000 -> 20,000) AND turnout scales proportionally
    # (6,000 -> 12,000), so turnout/voters ratio stays 0.60 -> must NOT blame endpoint regist_tot!
    annex = _usable_table(
        """
        CASE WHEN o = 3 AND y = 2020 THEN 20000 ELSE regist_tot END AS regist_tot,
        CASE WHEN o = 3 AND y = 2020 THEN 12000 ELSE turnout_tot END AS turnout_tot"""
    )
    assert _run_lists_duckdb(annex) == []
    if _has_docspec():
        annex_dir = tmp_path / "annex"
        annex_dir.mkdir()
        assert _run_lists_docspec(annex_dir, annex) == []

    # Detail part (remov_voterreq in timeseries_details) exceeding usual remov_tot surfaces alongside remov_tot!
    usable = _usable_table("CASE WHEN o = 1 AND y = 2014 THEN 4000 ELSE remov_tot END AS remov_tot")
    details = source("timeseries_details", [{"eavs_row_id": "1-2014", "remov_voterreq": 3500.0}])
    duck_rows = _run_lists_duckdb(usable, details=details)
    assert [(r["eavs_row_id"], r["question"], r["number"]) for r in duck_rows] == [
        ("1-2014", "remov_tot", 4000.0),
        ("1-2014", "remov_voterreq", 3500.0),
    ]
    assert "should have" not in duck_rows[0]["evidence"]
    assert "likely reason" not in duck_rows[0]["evidence"]
    if _has_docspec():
        doc_dir = tmp_path / "detail"
        doc_dir.mkdir()
        assert _run_lists_docspec(doc_dir, usable, details=details) == duck_rows


def test_m4_m11_numbers_above_total_details_fwab_and_active_guard() -> None:
    """M4 & M11: detail columns caught, prov_tot/count_tot pairs checked (FWAB-guarded), active-only regist_tot guarded."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    add_functions(con, "with_commas")
    det_cols = ", ".join(f'"{c}" DOUBLE' for c in answers.SOURCES["timeseries_details"]["columns"])
    det_cols = det_cols.replace('"eavs_row_id" DOUBLE', '"eavs_row_id" VARCHAR')
    con.execute(f"""
        CREATE TABLE survey_totals AS {duck_sql("survey_totals")};
        CREATE TABLE timeseries (eavs_row_id VARCHAR, "FIPSCode" VARCHAR, "Jurisdiction_Name" VARCHAR);
        CREATE TABLE jurisdictions (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR, canonical_geo_id VARCHAR);
        CREATE TABLE timeseries_details ({det_cols});
        CREATE TABLE survey_inconsistent_numbers (level VARCHAR, eavs_row_id VARCHAR, "Year" BIGINT, place_id VARCHAR, question VARCHAR);
        CREATE TABLE usable_numbers (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          office_code VARCHAR, place_id VARCHAR, place_name VARCHAR, question VARCHAR, number DOUBLE);
        INSERT INTO timeseries VALUES
          ('o1', '0100100000', 'Office 1'),
          ('o2', '0100300000', 'Office 2'),
          ('o3', '0100500000', 'Office 3'),
          ('o4', '0100700000', 'Office 4');
        INSERT INTO jurisdictions VALUES
          ('o1', 2024, 'AL', 'p1'),
          ('o2', 2024, 'AL', 'p2'),
          ('o3', 2024, 'AL', 'p3'),
          ('o4', 2024, 'AL', 'p4');
        INSERT INTO usable_numbers VALUES
          -- Office 1: prov_tot (10) < turnout_prov (100 in timeseries_details) -> caught!
          ('o1', 2024, 'AL', 'c1', 'p1', 'Office 1', 'prov_tot', 10.0),
          -- Office 2: count_tot (10) + fwab_count_tot (95) = 105 >= turnout_uocava (100) -> FWAB-guarded (not flagged)!
          ('o2', 2024, 'AL', 'c2', 'p2', 'Office 2', 'count_tot', 10.0),
          ('o2', 2024, 'AL', 'c2', 'p2', 'Office 2', 'fwab_count_tot', 95.0),
          -- Office 3: count_tot (10) + fwab_count_tot (0) < turnout_uocava (100) -> caught!
          ('o3', 2024, 'AL', 'c3', 'p3', 'Office 3', 'count_tot', 10.0),
          -- Office 4: active-only regist_tot == regist_actv with inactive > 1% -> regist_tot vs regist_inctv NOT flagged!
          ('o4', 2024, 'AL', 'c4', 'p4', 'Office 4', 'regist_tot', 1000.0),
          ('o4', 2024, 'AL', 'c4', 'p4', 'Office 4', 'regist_actv', 1000.0),
          ('o4', 2024, 'AL', 'c4', 'p4', 'Office 4', 'regist_inctv', 2000.0);
        INSERT INTO timeseries_details (eavs_row_id, turnout_prov, turnout_uocava) VALUES
          ('o1', 100.0, NULL), ('o2', NULL, 100.0), ('o3', NULL, 100.0), ('o4', NULL, NULL);
        CREATE TABLE all_usable_numbers AS {duck_sql("all_usable_numbers")};
    """)
    got = sorted(
        con.sql(f"SELECT eavs_row_id, question FROM ({duck_sql('numbers_above_total')})").fetchall()
    )
    assert ("o1", "prov_tot") in got and ("o1", "turnout_prov") in got
    assert ("o3", "count_tot") in got and ("o3", "turnout_uocava") in got
    assert all(r[0] != "o2" for r in got), "FWAB-explained count_tot must not be flagged"
    assert all(r[0] != "o4" for r in got), "Active-only regist_tot must not be flagged"


def test_m7_few_active_voters_sdr_and_statutory_exemptions() -> None:
    """M7: WY Natrona/Sweetwater (regist_actv + sdr_tot >= turnout_tot) and pre-2008 statutory SDR states exempted."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("SET integer_division = true")
    add_functions(con, "with_commas", "unless")
    rows = []
    for o in range(1, 13):
        for y in (2004, 2008, 2012, 2016, 2020):
            # Natrona/Sweetwater WY 2012: regist_actv=25000, regist_tot=25000, sdr_tot=4000, turnout_tot=28000
            # (turnout_tot > 1.05 * regist_tot yet <= regist_actv + sdr_tot -> must NOT be flagged!)
            if o == 1 and y == 2012:
                rows += [
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_actv", 25000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_tot", 25000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "sdr_tot", 4000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "turnout_tot", 28000.0),
                ]
            # Statutory SDR state WY in 2004 (pre-2008, sdr_tot not asked): 1.15x active voters -> exempt!
            elif o == 2 and y == 2004:
                rows += [
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_actv", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_tot", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "turnout_tot", 11500.0),
                ]
            # Statutory SDR state WY in 2004 with exact copy (10000 == 10000) -> STILL caught!
            elif o == 3 and y == 2004:
                rows += [
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_actv", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_tot", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "turnout_tot", 10000.0),
                ]
            else:
                rows += [
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_actv", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "regist_tot", 10000.0),
                    (f"{o}-{y}", y, "WY", f"c{o}", f"p{o}", f"Office {o}", "turnout_tot", 6000.0),
                ]
    con.execute("""
        CREATE TABLE usable_numbers (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          office_code VARCHAR, place_id VARCHAR, place_name VARCHAR, question VARCHAR, number DOUBLE);
    """)
    con.executemany("INSERT INTO usable_numbers VALUES (?,?,?,?,?,?,?,?)", rows)
    got = con.sql(f"SELECT eavs_row_id, question FROM ({duck_sql('few_active_voters')})").fetchall()
    assert all(r[0] != "1-2012" for r in got), "SDR-covered WY 2012 must not be flagged"
    assert all(r[0] != "2-2004" for r in got), "Pre-2008 statutory SDR <=1.25x must be exempt"
    assert any(r[0] == "3-2004" for r in got), (
        "Exact copy in pre-2008 statutory SDR must still be caught"
    )


def test_m7_unusual_states_nd_and_far_numbers_2020_covid_guard() -> None:
    """ND (no regist_tot) included in unusual_states; confnotc_update->nochange suppressed; 2020 COVID mail guarded."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("SET integer_division = true")
    add_functions(con, "with_commas", "unless")
    # Build ND (no regist_tot, positive turnout_tot) across 6 cycles with a 2020 pollplace spike,
    # plus AL with 2024 confnotc_nochange drop compensated by confnotc_update.
    skip = {
        "eavs_row_id",
        "Year",
        "State_Abbr",
        "State_Full",
        "FIPSCode",
        "Jurisdiction_Name",
        "county_fips",
        "pworker_recruit",
    }
    ts_cols = [c for c in answers.SOURCES["timeseries"]["columns"] if c not in skip]
    det_cols = [c for c in answers.SOURCES["timeseries_details"]["columns"] if c not in skip]
    con.execute(
        f"""
        CREATE TABLE timeseries (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          "FIPSCode" VARCHAR, "Jurisdiction_Name" VARCHAR, {", ".join(f'"{c}" DOUBLE' for c in ts_cols)});
        CREATE TABLE timeseries_details (eavs_row_id VARCHAR, {", ".join(f'"{c}" DOUBLE' for c in det_cols)});
        CREATE TABLE jurisdictions (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          canonical_geo_id VARCHAR, voters DOUBLE, {", ".join(f'"{c}" DOUBLE' for c in ts_cols)});
        CREATE TABLE survey_inconsistent_numbers (level VARCHAR, eavs_row_id VARCHAR, "Year" BIGINT, place_id VARCHAR, question VARCHAR);
        CREATE TABLE doubtful_numbers (eavs_row_id VARCHAR, "Year" VARCHAR, "State_Abbr" VARCHAR, question VARCHAR, number DOUBLE, unusual VARCHAR);
        """
    )
    for y in (2012, 2014, 2016, 2018, 2020, 2022, 2024):
        pp = 600.0 if y == 2020 else 50.0
        con.execute(
            'INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", turnout_tot, pollplace_ed_tot) VALUES (?,?,?,?,?,?,?)',
            [f"nd-{y}", y, "ND", "38001", "Adams", 10000.0, pp],
        )
        con.execute("INSERT INTO timeseries_details (eavs_row_id) VALUES (?)", [f"nd-{y}"])
        con.execute(
            'INSERT INTO jurisdictions (eavs_row_id, "Year", "State_Abbr", canonical_geo_id, voters, turnout_tot, pollplace_ed_tot) VALUES (?,?,?,?,?,?,?)',
            [f"nd-{y}", y, "ND", "38001", 10000.0, 10000.0, pp],
        )
        nochange = 0.0 if y == 2024 else 500.0
        update = 500.0 if y == 2024 else None
        con.execute(
            'INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name", regist_tot, turnout_tot, confnotc_nochange, confnotc_update) VALUES (?,?,?,?,?,?,?,?,?)',
            [f"al-{y}", y, "AL", "01001", "Autauga", 10000.0, 6000.0, nochange, update],
        )
        con.execute("INSERT INTO timeseries_details (eavs_row_id) VALUES (?)", [f"al-{y}"])
        con.execute(
            'INSERT INTO jurisdictions (eavs_row_id, "Year", "State_Abbr", canonical_geo_id, voters, regist_tot, turnout_tot, confnotc_nochange, confnotc_update) VALUES (?,?,?,?,?,?,?,?,?)',
            [f"al-{y}", y, "AL", "01001", 10000.0, 10000.0, 6000.0, nochange, update],
        )
    con.execute(f"CREATE TABLE state_question_sums AS {duck_sql('state_question_sums')}")
    us = con.sql(
        f'SELECT "State_Abbr", "Year", question, evidence FROM ({duck_sql("unusual_states")})'
    ).fetchall()
    nd_rows = [r for r in us if r[0] == "ND"]
    assert len(nd_rows) == 1 and nd_rows[0][1:3] == (2020, "pollplace_ed_tot")
    assert "registered voters" not in nd_rows[0][3]
    assert all(not (r[0] == "AL" and r[2] == "confnotc_nochange") for r in us)

    # far_numbers: 2020 COVID surge on turnout_mail (500 -> 5000) is masked, while drop to 0 is kept.
    fn_con = duckdb.connect(config={"threads": 1})
    fn_con.execute("SET integer_division = true")
    add_functions(fn_con, "with_commas")
    fn_rows = []
    for o in range(1, 13):
        for y in (2008, 2010, 2012, 2014, 2016, 2018, 2020):
            tm = 5000.0 if (o, y) == (1, 2020) else (0.0 if (o, y) == (2, 2020) else 500.0)
            fn_rows.append(
                (f"{o}-{y}", y, "AL", f"c{o}", f"p{o}", f"Office {o}", "turnout_mail", tm, None)
            )
    fn_con.execute("""
        CREATE TABLE usable_numbers (eavs_row_id VARCHAR, "Year" BIGINT, "State_Abbr" VARCHAR,
          office_code VARCHAR, place_id VARCHAR, place_name VARCHAR, question VARCHAR, number DOUBLE, turnout_allmail DOUBLE);
    """)
    fn_con.executemany("INSERT INTO usable_numbers VALUES (?,?,?,?,?,?,?,?,?)", fn_rows)
    fn_got = fn_con.sql(f"SELECT eavs_row_id, question FROM ({duck_sql('far_numbers')})").fetchall()
    assert ("1-2020", "turnout_mail") not in fn_got
    assert ("2-2020", "turnout_mail") in fn_got


def test_m7_state_mail_ballots_no_primary_fallback_and_ga_domestic_only() -> None:
    """state_mail_ballots never falls back to primaries (kind IN (1,2)) and filters GA to domestic ABSENTEE BY MAIL."""
    from test_state_mail_privacy import EMPTY

    with duckdb.connect(config={"threads": 1}) as con:
        con.execute(EMPTY)
        # CA primary-only year -> must emit 0 rows (never fall back to primary!).
        con.execute(
            "INSERT INTO california_mail_ballots VALUES (2024, '06001', '2024_primary', 1000, 800, 790, 10)"
        )
        # GA with both ABSENTEE BY MAIL (domestic) and UOCAVA -> only ABSENTEE BY MAIL counted!
        con.execute("""
            INSERT INTO georgia_mail_ballots VALUES
              (2024, '13121', 'ABSENTEE BY MAIL', 'A', '', 200.0),
              (2024, '13121', 'ABSENTEE BY MAIL', 'R', 'LATE', 20.0),
              (2024, '13121', 'UOCAVA', 'A', '', 50.0);
        """)
        rows = con.execute(f"""
            SELECT county_fips_2022, state_admin_mail_source, state_admin_mail_channel,
                   state_admin_mail_accepted, state_admin_mail_rejected
            FROM ({_duck_answer_sql("state_mail_ballots")})
            ORDER BY county_fips_2022
        """).fetchall()
    assert rows == [("13121", "ga_absentee", "ga_absentee_domestic", 200.0, 20.0)]


def test_wave1a_coordination_expected_churn_even_years_and_negative_count_guards(
    tmp_path: Path,
) -> None:
    """Wave 1A coordination: expected_churn ignores odd-year deaths; raw <0 counts never subtract from aggregates."""
    # 1. expected_churn: odd years (2019, 2021, 2023) must not produce phantom NULL rows.
    ec = duckdb.connect(config={"threads": 1})
    add_functions(ec, "share")
    ec.execute("""
        CREATE TABLE county_deaths AS SELECT * FROM (VALUES
          ('01001', 2018, 500.0), ('01001', 2019, 510.0), ('01001', 2020, 520.0),
          ('01001', 2021, 530.0), ('01001', 2022, 540.0), ('01001', 2023, 550.0)
        ) t(county_fips, "Year", deaths);
        CREATE TABLE county_moves AS SELECT * FROM (VALUES
          ('01001', 2018, 100.0, 900.0), ('01001', 2020, 100.0, 900.0), ('01001', 2022, 100.0, 900.0)
        ) t(county_fips, "Year", returns_that_left, returns_that_stayed);
        CREATE TABLE bridge_county_2020_2022 (county_fips_2020 VARCHAR, county_fips_2022 VARCHAR, voter_share_of_2020_county DOUBLE);
        CREATE TABLE county_cvap AS SELECT '01001' AS county_fips_2022, 40000.0 AS cvap_5yr_est;
    """)
    ec_years = [
        (r[0], r[1])
        for r in ec.sql(
            f'SELECT "Year", churn_components_complete FROM ({sql_of("expected_churn")}) ORDER BY "Year"'
        ).fetchall()
    ]
    assert ec_years == [(2018, True), (2020, True), (2022, True)]

    # 2. Raw negative count (-500) in timeseries stays intact in jurisdictions (not dropped as unanswered)
    #    and NEVER subtracts from state_totals, county_totals, or voters weights!
    con = _base_survey_con()
    con.execute("""
        INSERT INTO timeseries (eavs_row_id, "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name",
          regist_tot, turnout_tot, mail_ret) VALUES
          ('2024|AL|01001', 2024, 'AL', '0100100000', 'AUTAUGA', 100000, 60000, 5000),
          ('2024|AL|01003', 2024, 'AL', '0100300000', 'BALDWIN', 1000, -500, -200);
        INSERT INTO eavs_geo_bridge VALUES
          ('2024|AL|01001', '01001', 'county', false, '01001', '01001'),
          ('2024|AL|01003', '01003', 'county', false, '01003', '01003');
    """)
    for name in (
        "jurisdictions",
        "state_rows",
        "state_unmarked_rows",
        "state_totals",
        "county_rows",
        "county_totals",
    ):
        con.execute(f"CREATE TABLE {name} AS {sql_of(name)}")

    # State turnout_tot must be 60,000 (not 59,500!) and county 01003 turnout_tot/mail_ret must be NULL (not -500/-200).
    assert con.sql("SELECT turnout_tot, regist_tot FROM state_totals").fetchall() == [
        (60000.0, 101000.0)
    ]
    ct = {
        r[0]: r[1:]
        for r in con.sql(
            "SELECT county_fips_2022, eavs_turnout_tot, eavs_mail_ret FROM county_totals"
        ).fetchall()
    }
    assert ct["01001"] == (60000.0, 5000.0)
    assert ct["01003"] == (None, None)

    if _has_docspec():
        neg_dir = tmp_path / "neg"
        neg_dir.mkdir()
        tables = {
            t: con.table(t).to_arrow_table()
            for t in (
                "timeseries",
                "eavs_geo_bridge",
                "split_cities",
                "ct_county_shares",
                "corrections",
                "state_rates",
                "office_errors",
                "county_errors",
                "state_errors",
            )
        }
        steps = [
            answers.table_step(n)[0]
            for n in (
                "jurisdictions",
                "state_rows",
                "state_unmarked_rows",
                "state_totals",
                "county_rows",
                "county_totals",
            )
        ]
        out = _run_docspec(
            neg_dir,
            tables,
            steps,
            [
                (
                    "state_totals",
                    ["Year", "State_Abbr", "turnout_tot", "regist_tot"],
                    ["Year", "State_Abbr"],
                ),
                (
                    "county_totals",
                    ["Year", "county_fips_2022", "eavs_turnout_tot", "eavs_mail_ret"],
                    ["Year", "county_fips_2022"],
                ),
            ],
        )
        assert out["state_totals"][0]["turnout_tot"] == 60000.0
        ds_ct = {
            r["county_fips_2022"]: (r["eavs_turnout_tot"], r["eavs_mail_ret"])
            for r in out["county_totals"]
        }
        assert ds_ct["01003"] == (None, None)
