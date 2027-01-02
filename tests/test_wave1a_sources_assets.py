"""Unit and SQL regression tests for Wave 1A source rules, limits, negatives, and assets."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources"
ASSETS = ROOT / "answers" / "assets"


def _connect_survey_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        f"CREATE TABLE survey_lists AS FROM read_csv('{SOURCES / 'survey_lists.csv'}', "
        "types={'first_year': 'VARCHAR', 'last_year': 'VARCHAR'})"
    )
    con.execute(f"CREATE TABLE survey_limits AS FROM read_csv('{SOURCES / 'survey_limits.csv'}')")
    con.execute(
        """
        CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);
        CREATE TABLE survey_unmarked_numbers (
            eavs_row_id VARCHAR, question VARCHAR, section VARCHAR,
            "Year" BIGINT, "State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE
        );
        CREATE TABLE survey_place_codes (
            eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR
        );
        CREATE TABLE survey_answers (
            rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, years VARCHAR
        );
        CREATE TABLE county_deaths ("Year" BIGINT, county_fips VARCHAR, deaths BIGINT);
        """
    )
    return con


def _insert_office(
    con: duckdb.DuckDBPyConnection,
    year: int,
    state: str,
    code: str,
    values: dict[str, float],
    *,
    county_fips: str | None = None,
) -> str:
    row_id = f"{year}|{state}|{code}|OFFICE {code}|1"
    con.execute(
        "INSERT INTO survey_place_codes VALUES (?, ?, ?)",
        [row_id, code, county_fips],
    )
    for question, value in values.items():
        con.execute("INSERT INTO survey_numbers VALUES (?, ?, ?)", [row_id, question, value])
        con.execute(
            "INSERT INTO survey_unmarked_numbers VALUES (?, ?, ?, ?, ?, ?, ?)",
            [row_id, question, question.split("_", 1)[0], year, state, code, value],
        )
    return row_id


def test_b4_negative_counts_kept_in_survey_numbers_and_flagged_in_odd_offices() -> None:
    con = _connect_survey_db()
    con.execute(
        """
        CREATE TABLE survey_offices (line BIGINT, eavs_row_id VARCHAR);
        CREATE TABLE survey_final_answers (line BIGINT, question VARCHAR, answer DOUBLE);
        INSERT INTO survey_offices VALUES (1, '2004|CA|0605300000|MONTEREY COUNTY|1');
        INSERT INTO survey_final_answers VALUES
          (1, 'mail_rej_tot', -63584.0),
          (1, 'mail_ret', -99.0),
          (1, 'mail_count', -88.0),
          (1, 'mail_undel', -77.0),
          (1, 'mail_spoil', -66.0),
          (1, 'mail_unret', -99999.0),
          (1, 'regist_tot', 100000.0);
        """
    )
    nums = dict(
        con.execute(
            f"SELECT question, number FROM ({(SOURCES / 'survey_numbers.sql').read_text()}) t"
        ).fetchall()
    )
    # Non-sentinel real negative count stays visible; EAVS sentinels stay excluded.
    assert nums == {"mail_rej_tot": -63584.0, "regist_tot": 100000.0}

    _insert_office(
        con,
        2004,
        "CA",
        "0605300000",
        {"mail_rej_tot": -63584.0, "regist_tot": 100000.0},
    )
    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(SOURCES / 'survey_ways_of_voting.sql').read_text()}"
    )
    rows = con.execute(
        f"""
        SELECT reading, question, number, clearly_wrong
        FROM ({(SOURCES / "survey_odd_offices.sql").read_text()}) r
        WHERE reading = 'negative_count'
        """
    ).fetchall()
    assert rows == [("negative_count", "mail_rej_tot", -63584.0, True)]


def test_b7_strict_accounting_subsets_flagged_even_when_off_by_one() -> None:
    con = _connect_survey_db()
    _insert_office(
        con,
        2024,
        "VT",
        "5002528900",
        {
            "regist_tot": 1000,
            "sdr_tot": 4,
            "sdr_ed": 5,
            "dropbox_tot": 1,
            "dropbox_ed_tot": 2,
            "fpca_tot": 0,
            "fpca_rej_tot": 1,
            "fpca_rej_late": 30,
            "mail_ret": 10,
            "mail_ret_dropbox_tot": 11,
        },
    )
    # 2008 pollplace_ed_tot > pollplace_tot must be excluded (EAVS 2008 omitted election offices).
    _insert_office(con, 2008, "CT", "0900100000", {"pollplace_tot": 5, "pollplace_ed_tot": 40})
    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(SOURCES / 'survey_ways_of_voting.sql').read_text()}"
    )
    hits = {
        (r[0], r[1], r[2])
        for r in con.execute(
            f"""
            SELECT reading, question, clearly_wrong
            FROM ({(SOURCES / "survey_odd_offices.sql").read_text()}) r
            WHERE reading IN ('above_its_limit', 'total_below_a_part')
            """
        ).fetchall()
    }
    assert {
        ("above_its_limit", "sdr_ed", True),
        ("above_its_limit", "dropbox_ed_tot", True),
        ("above_its_limit", "fpca_rej_tot", True),
        ("above_its_limit", "fpca_rej_late", True),
        ("above_its_limit", "mail_ret_dropbox_tot", True),
        ("total_below_a_part", "sdr_tot", True),
        ("total_below_a_part", "dropbox_tot", True),
    } <= hits
    assert ("above_its_limit", "pollplace_ed_tot", True) not in hits


def test_m3_more_than_the_voters_suppresses_statewide_regime_shift_but_catches_isolated_outlier() -> (
    None
):
    con = _connect_survey_db()
    # State RS: 6 counties where 3/6 (50% >= 25%) jump above 1.0x voters in 2024 -> suppressed.
    for i in range(6):
        code = f"RS{i:03d}"
        for prior_yr in (2020, 2022):
            _insert_office(con, prior_yr, "RS", code, {"regist_tot": 2000, "confnotc_tot": 400})
        val = 5000 if i == 0 else (2500 if i < 3 else 400)
        _insert_office(con, 2024, "RS", code, {"regist_tot": 2000, "confnotc_tot": val})
    # State OK: 6 counties where only 1/6 (16.7% < 25%) jumps in 2024 -> flagged!
    for i in range(6):
        code = f"OK{i:03d}"
        for prior_yr in (2020, 2022):
            _insert_office(con, prior_yr, "OK", code, {"regist_tot": 2000, "confnotc_tot": 400})
        val = 5000 if i == 0 else 400
        _insert_office(con, 2024, "OK", code, {"regist_tot": 2000, "confnotc_tot": val})

    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(SOURCES / 'survey_ways_of_voting.sql').read_text()}"
    )
    flagged = {
        (r[0], r[1])
        for r in con.execute(
            f"""
            SELECT "State_Abbr", question
            FROM ({(SOURCES / "survey_odd_offices.sql").read_text()}) r
            WHERE reading = 'more_than_the_voters'
            """
        ).fetchall()
    }
    assert ("OK", "confnotc_tot") in flagged
    assert ("RS", "confnotc_tot") not in flagged


def test_m7_county_deaths_ingests_odd_years_and_uses_consecutive_24mo_deaths() -> None:
    contract = json.loads((SOURCES / "county_deaths.json").read_text(encoding="utf-8"))
    years = [
        y
        for server in contract["servers"]
        for y in server["customProperties"][0]["value"]["each"]["year"]
    ]
    assert 2021 in years
    assert 2005 in years and 2023 in years
    assert 2010 not in years

    con = _connect_survey_db()
    # Peak-COVID 2021 deaths=400 + 2022 deaths=100 => 24-month deaths_2yr=500 (not 2*100=200).
    # With remov_death=600: against 2*100=200 (2.2*200+50=490) it would FALSELY spike,
    # while against consecutive 2021+2022=500 (2.2*500+50=1150) it does NOT falsely spike!
    con.execute("INSERT INTO county_deaths VALUES (2019, '46102', 100), (2020, '46102', 100)")
    con.execute("INSERT INTO county_deaths VALUES (2021, '46102', 400), (2022, '46102', 100)")
    _insert_office(
        con, 2020, "SD", "4610200000", {"remov_death": 120, "remov_tot": 300}, county_fips="46102"
    )
    _insert_office(
        con, 2022, "SD", "4610200000", {"remov_death": 600, "remov_tot": 900}, county_fips="46102"
    )
    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(SOURCES / 'survey_ways_of_voting.sql').read_text()}"
    )
    spikes = con.execute(
        f"""
        SELECT eavs_row_id, other_number
        FROM ({(SOURCES / "survey_odd_offices.sql").read_text()}) r
        WHERE reading = 'remov_death_above_deaths'
        """
    ).fetchall()
    assert spikes == []


def test_m11_survey_odd_states_guards_nd_sdr_and_keeps_nd_in_country() -> None:
    con = _connect_survey_db()
    # ND has no regist_tot, only turnout_tot; SD has sdr_tot explaining turnout_tot > regist_tot.
    for i in range(6):
        _insert_office(con, 2024, "ND", f"38{i:03d}00000", {"turnout_tot": 1000, "regist_tot": 100})
        _insert_office(
            con,
            2024,
            "SD",
            f"46{i:03d}00000",
            {"regist_tot": 1000, "sdr_tot": 500, "turnout_tot": 1400},
        )
    # Country series: ND has NO regist_tot, only turnout_tot + mail_count across 5 cycles;
    # a 30x jump in 2024 must still be detected when ND is the only reporting state!
    for yr in (2016, 2018, 2020, 2022, 2024):
        mc = 3000 if yr == 2024 else 100
        _insert_office(con, yr, "ND", "3809900000", {"turnout_tot": 10000, "mail_count": mc})

    rows = con.execute((SOURCES / "survey_odd_states.sql").read_text()).fetchall()
    by_reading = {(r[0], r[1], r[2], r[3]) for r in rows}
    assert ("above_its_limit", "turnout_tot_and_regist_tot", "ND", 2024) not in by_reading
    assert ("above_its_limit", "turnout_tot_and_regist_tot", "SD", 2024) not in by_reading
    assert ("country_far_from_other_years", "mail_count", "US", 2024) in by_reading


def test_m1_survey_put_right_does_not_overwrite_negative_sentinel_as_zero_2006() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO regexp_like(s, pat) AS regexp_matches(s, pat)")
    con.execute(
        """
        CREATE TABLE survey_offices (line BIGINT, "Year" BIGINT, "State_Abbr" VARCHAR, "FIPSCode" VARCHAR);
        CREATE TABLE survey_filed (line BIGINT, question VARCHAR, number DOUBLE);
        CREATE TABLE survey_moved_answers (line BIGINT, question VARCHAR, source_line BIGINT);
        CREATE TABLE survey_added_up_again ("Year" BIGINT, "State_Abbr" VARCHAR, total VARCHAR, parts VARCHAR);
        CREATE TABLE survey_zeros_2006 (question VARCHAR, "State_Abbr" VARCHAR, counties VARCHAR);
        INSERT INTO survey_offices VALUES
          (1, 2006, 'AL', '0100100000'),
          (2, 2006, 'AL', '0100300000');
        INSERT INTO survey_filed VALUES (1, 'mail_ret', -99.0);
        INSERT INTO survey_zeros_2006 VALUES ('mail_ret', 'AL', '*');
        """
    )
    rows = con.execute((SOURCES / "survey_put_right.sql").read_text()).fetchall()
    # Line 1 has explicit -99 sentinel -> must NOT be overwritten to 0;
    # Line 2 has NULL -> filled with 0.
    by_line = {r[1]: (r[3], r[4]) for r in rows}
    assert 1 not in by_line
    assert by_line[2] == (0.0, "zero_2006")


def test_b12_doubtful_numbers_neutral_prose_and_vt_sos_citations() -> None:
    with (ASSETS / "doubtful_numbers.csv").open(newline="", encoding="utf-8") as handle:
        doubtful = list(csv.DictReader(handle))
    clark = [r for r in doubtful if r["eavs_row_id"] == "2024|OH|3902300000|CLARK COUNTY|1"]
    assert len(clark) == 2
    for row in clark:
        assert "should have" not in row["unusual"].lower()
        assert "own numbers" not in row["unusual"].lower()
        assert "We don't know what accounts for that difference." in row["unusual"]

    nc_pworker = [
        r
        for r in doubtful
        if r["Year"] == "2024" and r["State_Abbr"] == "NC" and r["question"].startswith("pworker_")
    ]
    assert len(nc_pworker) == 6
    for row in nc_pworker:
        assert row["unusual"].startswith("The counties whose numbers we can use reported ")

    with (ASSETS / "upstream_errata.csv").open(newline="", encoding="utf-8") as handle:
        errata = {r["erratum_id"]: r for r in csv.DictReader(handle)}
    for eid in (
        "VT_2022_ELECTION_DAY_PARTLY_MISSING",
        "VT_2022_MORE_BALLOTS_THAN_THE_STATE_COUNTED",
        "VT_2024_ELECTION_DAY_PARTLY_MISSING",
    ):
        assert "outside.vermont.gov/dept/sos/" in errata[eid]["source_reference"]
        assert "MEDSL" not in errata[eid]["source_reference"]
    assert "IL_2024_FAR_BELOW_USUAL" not in errata
    assert "OH_2022_FAR_BELOW_USUAL" not in errata
    assert "UT_2018_FPCA_LATE_ABOVE_REJECTED" not in errata


def test_blocker6_counts_other_voters_does_not_judge_eac_compliant_counties_wrong() -> None:
    con = _connect_survey_db()
    # 5 active-only offices + 1 EAC-compliant (active+inactive) office -> listed, clearly_wrong=False.
    for i in range(6):
        tot = 1100 if i == 5 else 1000
        _insert_office(
            con,
            2014,
            "CA",
            f"06{i:03d}00000",
            {"regist_tot": tot, "regist_actv": 1000, "regist_inctv": 100},
        )
    # 5 EAC-compliant offices + 1 active-only outlier -> clearly_wrong=True.
    for i in range(6):
        tot = 1000 if i == 5 else 1100
        _insert_office(
            con,
            2014,
            "TX",
            f"48{i:03d}00000",
            {"regist_tot": tot, "regist_actv": 1000, "regist_inctv": 100},
        )
    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(SOURCES / 'survey_ways_of_voting.sql').read_text()}"
    )
    rows = con.execute(
        f"""
        SELECT "State_Abbr", clearly_wrong
        FROM ({(SOURCES / "survey_odd_offices.sql").read_text()}) r
        WHERE reading = 'counts_other_voters'
        ORDER BY 1
        """
    ).fetchall()
    assert rows == [("CA", False), ("TX", True)]


def test_blocker3_errata_figures_regex_accepts_negative_numbers() -> None:
    contract = json.loads((SOURCES / "survey_errata.json").read_text(encoding="utf-8"))
    [rule] = [q for q in contract["schema"][0]["quality"] if q["id"] == "figures_are_as_filed"]
    assert "(blank|-?[0-9]" in rule["query"]


def test_survey_inconsistent_numbers_contract_allows_real_negatives_and_blocks_sentinels() -> None:
    contract = json.loads(
        (ROOT / "answers" / "contracts" / "survey_inconsistent_numbers.json").read_text(
            encoding="utf-8"
        )
    )
    schema = contract["schema"][0]
    [filed_prop] = [p for p in schema["properties"] if p["name"] == "filed_number"]
    assert "minimum" not in filed_prop.get("logicalTypeOptions", {})
    [sentinel_rule] = [q for q in schema["quality"] if q["id"] == "filed_number_not_sentinel"]

    con = duckdb.connect()
    con.execute("CREATE TABLE t (filed_number DOUBLE)")
    con.execute("INSERT INTO t VALUES (-408.0), (-1.0), (0.0), (42.0)")
    query = sentinel_rule["query"].replace("${object}", "t")
    assert con.execute(query).fetchone() == (0,)

    for sentinel in (-66.0, -77.0, -88.0, -99.0, -99999.0):
        con.execute("DELETE FROM t")
        con.execute("INSERT INTO t VALUES (?)", [sentinel])
        assert con.execute(query).fetchone() == (1,), f"sentinel {sentinel} must fail rule"


def test_transparency_scorecard_jurisdiction_conserves_n_asked_with_negative_anomaly() -> None:
    con = duckdb.connect()
    con.execute("CREATE MACRO proportion(n, d) AS CASE WHEN d > 0 THEN 1.0 * n / d ELSE NULL END")
    con.execute(
        "CREATE MACRO completeness_tier(s) AS "
        "CASE WHEN s >= 0.8 THEN 'high' WHEN s >= 0.5 THEN 'moderate' ELSE 'low' END"
    )
    cols = [
        "turnout_tot",
        "regist_tot",
        "regist_actv",
        "reg_tot",
        "reg_valid",
        "reg_updt",
        "reg_rej",
        "remov_tot",
        "mail_trans_tot",
        "mail_ret",
        "mail_rej_tot",
        "prov_tot",
        "prov_countfull",
        "prov_countpart",
        "prov_rej",
        "prov_oth",
        "trans_tot",
        "retrn_tot",
        "count_tot",
        "rej_tot",
        "rej_late_tot",
        "rej_sign_tot",
        "fpca_rej_tot",
        "mail_cure_tot",
        "mail_cure_count",
        "mail_cure_rej",
        "dropbox_tot",
        "dropbox_ed_tot",
        "dropbox_ev_tot",
        "mail_ret_dropbox_tot",
        "confnotc_tot",
        "confnotc_udeliv",
        "confnotc_unret",
        "confnotc_nochange",
        "confnotc_update",
        "sdr_tot",
        "sdr_ed",
        "sdr_noed",
        "pworker_tot",
        "pworker_new",
        "drenovvpat_use",
        "epb_use",
    ]
    col_defs = ", ".join(f"{c} DOUBLE" for c in cols)
    con.execute(
        f'CREATE TABLE timeseries (eavs_row_id VARCHAR, "Year" BIGINT, "State_Full" VARCHAR, '
        f'"State_Abbr" VARCHAR, "FIPSCode" VARCHAR, county_fips VARCHAR, '
        f'"Jurisdiction_Name" VARCHAR, {col_defs})'
    )
    con.execute(f"CREATE TABLE timeseries_codes (eavs_row_id VARCHAR, {col_defs})")
    con.execute("CREATE TABLE lost_answer_errors (eavs_row_id VARCHAR, variable VARCHAR)")
    con.execute("CREATE TABLE filled_in_answers (eavs_row_id VARCHAR, variable VARCHAR)")
    con.execute("CREATE TABLE scorecard_questions (variable VARCHAR)")

    # 1 negative anomaly (turnout_tot=-408), 1 blank (regist_tot=NULL), 1 -66, 1 -77, 1 -88, 1 -99, 36 reported.
    answers_vals: list[float | None] = [-408.0, None, None, None, None, None] + [10.0] * 36
    codes_vals: list[float | None] = [None, None, -66.0, -77.0, -88.0, -99.0] + [None] * 36
    placeholders = ", ".join(["?"] * len(cols))
    con.execute(
        f"INSERT INTO timeseries VALUES ('2024|CA|0600100000|TEST|1', 2024, 'California', 'CA', "
        f"'0600100000', '06001', 'TEST', {placeholders})",
        answers_vals,
    )
    con.execute(
        f"INSERT INTO timeseries_codes VALUES ('2024|CA|0600100000|TEST|1', {placeholders})",
        codes_vals,
    )
    sql = (
        (ROOT / "answers" / "tables" / "transparency_scorecard_jurisdiction.sql")
        .read_text(encoding="utf-8")
        .replace("make_array(", "list_value(")
    )
    row = con.execute(
        f"SELECT n_asked, n_reported, n_not_available, n_not_applicable, n_valid_skip, n_blank, "
        f"n_not_asked FROM ({sql}) q"
    ).fetchone()
    assert row is not None
    n_asked, n_rep, n_na, n_nap, n_vs, n_blank, n_not_asked = row
    assert n_not_asked == 1
    assert n_asked == 41
    assert n_rep == 36
    assert n_na == 1
    assert n_nap == 1
    assert n_vs == 1
    assert n_blank == 2  # 1 NULL + 1 negative non-sentinel (-408)
    assert n_rep + n_na + n_nap + n_vs + n_blank == n_asked
