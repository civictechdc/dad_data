"""Parity, metric-bound, and SQL-guard tests for Wave 4 DataFusion OOM twin rewrites."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import subprocess

import duckdb
import pyarrow.parquet as pq
import pytest
from test_survey_oom_parity import (
    HERE,
    ROOT,
    _assert_tables_equal,
    _connect,
    _create_survey_lists_sql,
    _docspec_output_spec,
    _extract_exists_blocks,
    _find_docspec,
    _row_id,
    _strip_sql_comments,
)

TWIN_TABLES = ("survey_broken_lists", "survey_proven_totals", "survey_odd_offices")
BASE_DDL = (
    "CREATE TABLE survey_numbers (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE);"
    "CREATE TABLE survey_unmarked_numbers ("
    'eavs_row_id VARCHAR, question VARCHAR, section VARCHAR, "Year" BIGINT, '
    '"State_Abbr" VARCHAR, office_code VARCHAR, number DOUBLE, size DOUBLE, usual_size DOUBLE);'
    'CREATE TABLE survey_answers (rule VARCHAR, "State_Abbr" VARCHAR, place_id VARCHAR, '
    "years VARCHAR);"
    "CREATE TABLE survey_place_codes ("
    "eavs_row_id VARCHAR, place_id VARCHAR, county_fips_2022 VARCHAR);"
)
UNMARKED_COLS = (
    'eavs_row_id, question, section, "Year", "State_Abbr", office_code, number, size, usual_size'
)


def _insert_num(
    con: duckdb.DuckDBPyConnection,
    rid: str,
    yr: int,
    st: str,
    code: str,
    question: str,
    number: float,
    *,
    unmarked: bool = True,
) -> None:
    con.execute("INSERT INTO survey_numbers VALUES (?, ?, ?)", [rid, question, number])
    if unmarked:
        con.execute(
            f"INSERT INTO survey_unmarked_numbers ({UNMARKED_COLS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            [rid, question, question.split("_", 1)[0], yr, st, code, number],
        )


def _put_office(
    con: duckdb.DuckDBPyConnection,
    yr: int,
    st: str,
    code: str,
    values: dict[str, float],
    *,
    place_id: str | None = None,
    fips: str | None = None,
    marked: set[str] | None = None,
) -> str:
    rid = _row_id(yr, st, code, f"{st} {code}")
    con.execute(
        "INSERT INTO survey_place_codes VALUES (?, ?, ?)", [rid, place_id or code, fips or code]
    )
    skip = marked or set()
    for q, v in values.items():
        _insert_num(con, rid, yr, st, code, q, v, unmarked=q not in skip)
    return rid


def _parse_step_peaks(output: str) -> list[int]:
    peaks: list[int] = []
    for line in output.splitlines():
        if "[docspec-metric]" in line and ('"event":"step"' in line or '"event": "step"' in line):
            peak = json.loads(line.split("]", 1)[1].strip()).get("pool_reserved_peak")
            assert isinstance(peak, int) and peak >= 0
            peaks.append(peak)
    return peaks


def _run_docspec_with_metrics(
    tmp_path: Path,
    docspec: str,
    con: duckdb.DuckDBPyConnection,
    table: str,
    inputs: tuple[str, ...],
) -> tuple[list[tuple], list[int]]:
    """Run `docspec --limits limits.json job --spec`, assert metric bounds & DuckDB parity."""
    inputs_dir, out_dir, work_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "work"
    for folder in (inputs_dir, out_dir, work_dir):
        folder.mkdir()
    input_specs = []
    for name in inputs:
        path = inputs_dir / f"{name}.parquet"
        con.execute(f"COPY {name} TO '{path}' (FORMAT parquet)")
        input_specs.append({"kind": "parquet", "name": name, "path": str(path.resolve())})

    sql = (HERE / f"{table}.sql").read_text(encoding="utf-8")
    con.execute(f"CREATE TABLE {table} AS {sql}")
    spec_path = tmp_path / "job.json"
    spec_path.write_text(
        json.dumps(
            {
                "id": f"parity_{table}",
                "scratch": str(work_dir.resolve()),
                "functions": [{"path": str((ROOT / "functions").resolve())}],
                "inputs": input_specs,
                "steps": [{"name": table, "sql": sql, "materialize": True}],
                "outputs": [_docspec_output_spec(table, out_dir)],
            }
        ),
        encoding="utf-8",
    )
    limits_path = ROOT / "limits.json"
    memory_bytes = json.loads(limits_path.read_text(encoding="utf-8"))["memory_bytes"]
    proc = subprocess.run(
        [docspec, "--limits", str(limits_path), "job", "--spec", str(spec_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"docspec failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    peaks = _parse_step_peaks(f"{proc.stderr}\n{proc.stdout}")
    assert peaks, f"missing [docspec-metric] step event for {table}"
    for peak in peaks:
        assert math.isfinite(peak) and 0 <= peak < memory_bytes

    props = json.loads((HERE / f"{table}.json").read_text(encoding="utf-8"))["schema"][0][
        "properties"
    ]
    pk_cols = [
        f'"{c["name"]}"'
        for c in sorted(
            (p for p in props if p.get("primaryKey")), key=lambda p: p["primaryKeyPosition"]
        )
    ]
    order = f"ORDER BY {', '.join(pk_cols)}"
    duck_rows = con.execute(f"SELECT * FROM {table} {order}").fetchall()
    df_con = duckdb.connect()
    df_con.register("df_out", pq.read_table(out_dir / f"{table}.parquet"))
    df_rows = df_con.execute(f"SELECT * FROM df_out {order}").fetchall()
    _assert_tables_equal(duck_rows, df_rows, table)
    return df_rows, peaks


def test_docspec_datafusion_survey_broken_lists_matches_duckdb(tmp_path: Path) -> None:
    """DataFusion matches DuckDB across all 5 `survey_broken_lists` readings & negative controls."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    con = _connect()
    con.execute(
        _create_survey_lists_sql() + BASE_DDL + "CREATE TABLE survey_usual_numbers ("
        "eavs_row_id VARCHAR, question VARCHAR, size DOUBLE, usual_size DOUBLE, "
        "above_zero BOOLEAN);"
    )

    def put(code: str, marked: set[str] | None = None, **values: float) -> str:
        return _put_office(con, 2022, "AL", code, values, marked=marked)

    # 1. parts_of_a_wrong_total: above_zero >= 2 (answered=True), single-part distance, & neg ctrl.
    put("01001", {"trans_tot"}, trans_tot=100, trans_us=60, trans_oc=40)
    r_dist = put("01002", {"trans_tot"}, trans_tot=100, trans_us=100, trans_oc=0)
    r_neg = put("01003", {"trans_tot"}, trans_tot=100, trans_us=100, trans_oc=0)
    con.executemany(
        "INSERT INTO survey_usual_numbers VALUES (?, ?, ?, ?, ?)",
        [
            (r_dist, "trans_tot", 3.0, 0.0, True),
            (r_dist, "trans_us", 2.0, 0.0, True),
            (r_neg, "trans_tot", 3.0, 0.0, True),
            (r_neg, "trans_us", 0.0, 0.0, True),
        ],
    )
    # 2. parts_above_total: reg_valid positive, reg_prereg-suppressed neg ctrl, still-over w/ prereg.
    put("01004", reg_valid=100, regnew_dmv=90, regnew_mail=70)
    put("01005", reg_valid=100, regnew_dmv=90, regnew_mail=70, reg_prereg=50)
    put("01006", reg_valid=100, regnew_dmv=120, regnew_mail=90, reg_prereg=10)
    # 3. zeros_for_parts: populate common parts on 3 siblings so 5 * asked >= offices.
    put("01007", remov_tot=100, remov_death=0, remov_moved=0)
    for code in ("01001", "01002", "01003"):
        rid = _row_id(2022, "AL", code, f"AL {code}")
        for q, v in (("remov_tot", 20.0), ("remov_death", 10.0), ("remov_moved", 10.0)):
            _insert_num(con, rid, 2022, "AL", code, q, v)
    # 4. parts_match_other_total: _oth dup exclusion, plain reg_valid/reg_dup, bidir & unidir UOCAVA.
    put("01008", reg_valid=200, reg_dup=500, regnew_dmv=300, regnew_mail=200, regnew_oth1=200)
    put("01009", reg_valid=200, reg_dup=500, regnew_dmv=300, regnew_mail=200)
    put("01010", trans_tot=100, retrn_tot=200, trans_us=120, trans_oc=80, retrn_us=60, retrn_oc=40)
    put("01011", trans_tot=100, retrn_tot=200, trans_us=120, trans_oc=80, retrn_us=50, retrn_oc=40)
    # 5. zero_counted: count_tot and mail_count.
    put("01012", count_tot=0, retrn_tot=80, rej_tot=20, turnout_uocava=40)
    put("01013", mail_count=0, mail_ret=75)
    con.execute(
        "INSERT INTO survey_answers VALUES ('parts_can_be_right.trans_tot', 'AL', '01001', '2022')"
    )

    rows, peaks = _run_docspec_with_metrics(
        tmp_path,
        docspec,
        con,
        "survey_broken_lists",
        (
            "survey_numbers",
            "survey_unmarked_numbers",
            "survey_usual_numbers",
            "survey_place_codes",
            "survey_answers",
            "survey_lists",
        ),
    )
    print(f"survey_broken_lists pool_reserved_peak={max(peaks)}")
    assert {r[1] for r in rows} == {
        "parts_of_a_wrong_total",
        "parts_above_total",
        "zeros_for_parts",
        "parts_match_other_total",
        "zero_counted",
    }
    assert {r[-1] for r in rows} == {True, False}
    keys = {(r[0].split("|")[2], r[1], r[2], r[3]) for r in rows}
    expected_in = {
        ("01001", "parts_of_a_wrong_total", "trans_tot", "voter"),
        ("01002", "parts_of_a_wrong_total", "trans_tot", "voter"),
        ("01004", "parts_above_total", "reg_valid", "source"),
        ("01006", "parts_above_total", "reg_valid", "source"),
        ("01007", "zeros_for_parts", "remov_tot", "reason"),
        ("01008", "parts_match_other_total", "reg_valid", "source:reg_dup"),
        ("01009", "parts_match_other_total", "reg_valid", "source:reg_dup"),
        ("01010", "parts_match_other_total", "trans_tot", "voter:retrn_tot"),
        ("01010", "parts_match_other_total", "retrn_tot", "voter:trans_tot"),
        ("01012", "zero_counted", "count_tot", "ballots that came back or voters"),
        ("01013", "zero_counted", "mail_count", "ballots sent or returned, or voters"),
    }
    expected_out = {
        ("01003", "parts_of_a_wrong_total", "trans_tot", "voter"),
        ("01005", "parts_above_total", "reg_valid", "source"),
        ("01011", "parts_match_other_total", "trans_tot", "voter:retrn_tot"),
    }
    assert expected_in <= keys and not (expected_out & keys)


def test_docspec_datafusion_survey_proven_totals_matches_duckdb(tmp_path: Path) -> None:
    """DataFusion matches DuckDB across all 6 `survey_proven_totals` proofs & negative controls."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    con = _connect()
    con.execute(
        _create_survey_lists_sql() + BASE_DDL + "CREATE TABLE survey_corrections ("
        "level VARCHAR, survey_row VARCHAR, wrong_columns VARCHAR, erratum_id VARCHAR);"
    )

    def put(yr: int, code: str, marked: set[str] | None = None, **values: float) -> str:
        return _put_office(con, yr, "AL", code, values, marked=marked)

    def mark(yr: int, code: str, cols: str, erratum: str) -> None:
        con.execute(
            "INSERT INTO survey_corrections VALUES ('row', ?, ?, ?)",
            [f"{yr}|AL|{code}|AL {code}", cols, erratum],
        )

    # 1. other_answers: multi-list confnotc_tot + mail_rej_tot with other_years_disagree True/False.
    put(2022, "01001", confnotc_tot=100, confnotc_nochange=150, confnotc_unret=40, confrsn_moved=60)
    for code, prior in (("01002", 100.0), ("01003", 20.0)):
        for yr in (2016, 2018, 2020):
            put(yr, code, mail_rej_tot=prior)
        put(
            2022,
            code,
            {"mail_rej_tot"},
            mail_ret=100,
            mail_count=80,
            mail_rej_tot=20,
            mail_rej_late=100,
        )
        mark(2022, code, "^(mail_rej_tot)$", "AL_2022_TOTAL_DOES_NOT_FIT_ITS_PARTS")
    # 2. parts_without_one: twin is_repeated, second-list adds_up, and other_years fit.
    put(
        2022, "01004", remov_tot=100, remov_death=60, remov_moved=20, remov_novote=20, remov_oth1=20
    )
    put(
        2022,
        "01005",
        confnotc_tot=100,
        confnotc_nochange=60,
        confnotc_unret=40,
        confrsn_moved=70,
        confrsn_death=30,
        confrsn_oth1=40,
    )
    for yr in (2016, 2018, 2020):
        put(yr, "01006", remov_tot=100)
    put(2022, "01006", remov_tot=100, remov_death=60, remov_moved=40, remov_oth1=35)
    # 3. twice_its_parts: is_marked=True and is_marked=False.
    put(2022, "01007", {"remov_death"}, remov_tot=200, remov_death=60, remov_moved=40)
    mark(2022, "01007", "^(remov_death)$", "AL_2022_TOTAL_DOES_NOT_FIT_ITS_PARTS")
    put(2022, "01008", remov_tot=200, remov_death=60, remov_moved=40)
    # 4. one_full_list: reg_tot/kind with change-of-address (fires) vs without (suppressed).
    for code, extra in (("01009", "reg_injurischng"), ("01010", "reg_rej")):
        put(
            2022,
            code,
            {"reg_tot"},
            reg_tot=600,
            reg_valid=300,
            reg_dup=100,
            regtot_mail=500,
            regtot_dmv=450,
            **{extra: 200},
        )
        mark(2022, code, "^(reg_tot)$", "AL_2022_SOURCES_DO_NOT_FIT_ALL_FORMS")
    # 5. own_list_next_to_zero.
    put(
        2022,
        "01011",
        {"rej_tot", "rej_late_tot"},
        rej_tot=0,
        rej_late_tot=20,
        rej_late_us=12,
        rej_late_oc=8,
    )
    mark(2022, "01011", "^(rej_tot|rej_late_tot)$", "AL_2022_ZEROS_IN_A_LIST")
    # 6. surveys_before_and_after: regist_tot (is_marked=True) and regist_actv.
    for code, mid_val in (("01012", 1000.0), ("01013", 800.0)):
        for yr in (2018, 2022):
            put(yr, code, regist_tot=1000, regist_actv=800, regist_inctv=200)
        put(
            2020,
            code,
            {"regist_tot"} if code == "01012" else set(),
            regist_tot=mid_val,
            regist_actv=mid_val,
            regist_inctv=200,
        )
    mark(2020, "01012", "^(regist_tot)$", "AL_2020_COUNTS_OTHER_VOTERS")
    con.execute(
        "INSERT INTO survey_answers VALUES ('proven_total_stays.mail_rej_tot', 'AL', '01003', '2022')"
    )

    rows, peaks = _run_docspec_with_metrics(
        tmp_path,
        docspec,
        con,
        "survey_proven_totals",
        (
            "survey_numbers",
            "survey_unmarked_numbers",
            "survey_corrections",
            "survey_place_codes",
            "survey_answers",
            "survey_lists",
        ),
    )
    print(f"survey_proven_totals pool_reserved_peak={max(peaks)}")
    assert {r[2] for r in rows} == {
        "other_answers",
        "parts_without_one",
        "twice_its_parts",
        "one_full_list",
        "own_list_next_to_zero",
        "surveys_before_and_after",
    }
    assert {r[-1] for r in rows} == {True, False}
    by_key = {(r[0].split("|")[2], r[1], r[2]): r for r in rows}
    assert by_key[("01002", "mail_rej_tot", "other_answers")][11] is True
    assert by_key[("01003", "mail_rej_tot", "other_answers")][11] is False
    assert by_key[("01003", "mail_rej_tot", "other_answers")][13] is True
    assert by_key[("01007", "remov_tot", "twice_its_parts")][12] is True
    assert by_key[("01008", "remov_tot", "twice_its_parts")][12] is False
    assert {
        ("01001", "confnotc_tot", "other_answers"),
        ("01004", "remov_tot", "parts_without_one"),
        ("01005", "confnotc_tot", "parts_without_one"),
        ("01006", "remov_tot", "parts_without_one"),
        ("01009", "reg_tot", "one_full_list"),
        ("01011", "rej_late_tot", "own_list_next_to_zero"),
        ("01012", "regist_tot", "surveys_before_and_after"),
        ("01013", "regist_actv", "surveys_before_and_after"),
    } <= set(by_key)
    assert ("01010", "reg_tot", "one_full_list") not in by_key


def test_docspec_datafusion_survey_odd_offices_matches_duckdb(tmp_path: Path) -> None:
    """DataFusion matches DuckDB across all 19 `survey_odd_offices` readings & negative controls."""
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")

    con = _connect()
    con.execute(
        _create_survey_lists_sql()
        + f"CREATE TABLE survey_limits AS SELECT * FROM read_csv('{HERE / 'survey_limits.csv'}');"
        + BASE_DDL
        + 'CREATE TABLE county_deaths ("Year" BIGINT, county_fips VARCHAR, deaths BIGINT);'
    )

    def put(yr: int, st: str, code: str, fips: str | None = None, **values: float) -> None:
        _put_office(con, yr, st, code, values, place_id=f"{st}{code}", fips=fips)

    # FB: far_below_usual (answered=True) + silent state suppression on mail_ret (3/10 >= 1/4).
    for i in range(10):
        for yr in (2012, 2014, 2016, 2018, 2020, 2022):
            reg = 10.0 if (yr == 2022 and i == 0) else 1000.0
            mail = 10.0 if (yr == 2022 and i < 3) else 1000.0
            put(yr, "FB", f"{i + 1:02d}", reg_tot=reg, mail_ret=mail)
    # LO: voters_left_over, everyone_on_election_day, voters_twice, part_is_the_total (+ all-mail neg).
    lo_2022 = (
        {"turnout_tot": 1000, "turnout_ed": 500, "turnout_ev": 10, "turnout_mail": 300},
        {"turnout_tot": 1000, "turnout_ed": 1000, "mail_count": 50},
        {
            "turnout_tot": 1000,
            "turnout_ed": 400,
            "turnout_ev": 300,
            "turnout_mail": 300,
            "turnout_allmail": 300,
        },
        {
            "turnout_tot": 1000,
            "turnout_ed": 500,
            "turnout_ev": 200,
            "turnout_mail": 300,
            "remov_tot": 500,
            "remov_novote": 500,
            "remov_death": 50,
        },
        {
            "turnout_tot": 1000,
            "turnout_mail": 1000,
            "turnout_allmail": 1000,
            "turnout_uocava": 50,
            "turnout_ed": 0,
            "turnout_ev": 0,
        },
        {"turnout_tot": 1000, "turnout_ed": 500, "turnout_ev": 200, "turnout_mail": 300},
    )
    for i, vals in enumerate(lo_2022):
        put(
            2018,
            "LO",
            f"{i + 1:02d}",
            turnout_tot=1000,
            turnout_ed=500,
            turnout_ev=200,
            turnout_mail=300,
            mail_count=300,
        )
        put(2022, "LO", f"{i + 1:02d}", **vals)
    # LM: total_below_a_part, above_its_limit, nobody_removed, more_than_the_voters, voters_as_places, overseas x2, machines, fraction.
    put(
        2022,
        "LM",
        "01",
        remov_tot=100,
        remov_death=200,
        confnotc_tot=1000,
        confnotc_unret=1010,
        mail_ret=100,
        mail_count=80,
        mail_rej_tot=60,
        retrn_tot=50,
        fwab_count_tot=20,
        fwab_rec_tot=50,
        turnout_uocava=200,
        count_tot=90,
        regist_tot=1000,
        sdr_tot=200,
        turnout_tot=1600,
    )
    put(2022, "LM", "02", regist_tot=1000, sdr_tot=500, turnout_tot=1600)
    put(2022, "LM", "03", regist_tot=6000, remov_tot=0)
    for yr, notices in ((2018, 500.0), (2020, 500.0), (2022, 5000.0)):
        put(yr, "LM", "04", regist_tot=2000, confnotc_tot=notices)
    put(2022, "LM", "05", turnout_tot=1000, pollplace_ed_tot=400)
    for yr in (2016, 2018, 2020):
        put(yr, "LM", "06", trans_tot=5, retrn_tot=4, count_tot=3, turnout_uocava=3)
    put(
        2022,
        "LM",
        "06",
        turnout_tot=5000,
        mail_count=600,
        mail_ret=600,
        mail_trans_tot=600,
        count_tot=600,
        turnout_uocava=600,
    )
    put(2022, "LM", "07", bmd_count1=300, turnout_tot=1000, mail_spoil=1.5)
    # PV: prov_countfull compliance; CV: counts_other_voters; CD: code_as_number.
    for i in range(6):
        c = f"{i + 1:02d}"
        put(
            2022, "PV", c, turnout_prov=50 if i == 5 else 100, prov_countfull=200 if i == 5 else 100
        )
        put(2022, "CV", c, regist_tot=1100 if i == 5 else 1000, regist_actv=1000, regist_inctv=100)
        put(2022, "CD", c, epb_count1=75 if i == 5 else 77)
    # MS: mail_swap_reciprocal (8/10 compliant, 09 <-> 10 swapped).
    for i in range(10):
        tm, mc = (3000, 1000) if i == 8 else (1000, 3000) if i == 9 else (1000, 1000)
        put(2022, "MS", f"{i + 1:02d}", turnout_mail=tm, mail_count=mc)
    # DT: remov_death_above_deaths + remov_death_swapped (<20% low baseline: 1/6).
    dt_specs = ((200, 350, 1000),) * 3 + ((200, 1000, 1200), (100, 600, 1500), (300, 200, 500))
    for i, (deaths, rd, rt) in enumerate(dt_specs):
        fips = f"9000{i + 1}"
        con.execute("INSERT INTO county_deaths VALUES (2022, ?, ?)", [fips, deaths])
        if i == 3:
            con.execute("INSERT INTO county_deaths VALUES (2020, ?, 200)", [fips])
            put(2020, "DT", fips, fips=fips, remov_death=350, remov_tot=1000)
        put(2022, "DT", fips, fips=fips, remov_death=rd, remov_tot=rt)
    # DL: death_low_baseline suppression negative control (2/6 = 33.3% >= 20% below 0.45x).
    dl_specs = ((100, 600, 1500), (300, 200, 500), (200, 100, 500)) + ((200, 350, 1000),) * 3
    for i, (deaths, rd, rt) in enumerate(dl_specs):
        fips = f"9100{i + 1}"
        con.execute("INSERT INTO county_deaths VALUES (2022, ?, ?)", [fips, deaths])
        put(2022, "DL", fips, fips=fips, remov_death=rd, remov_tot=rt)
    con.execute(
        "INSERT INTO survey_answers VALUES ('number_can_be_right.reg_tot', 'FB', 'FB01', '2022')"
    )
    con.execute(
        f"CREATE TABLE survey_ways_of_voting AS {(HERE / 'survey_ways_of_voting.sql').read_text()}"
    )

    rows, peaks = _run_docspec_with_metrics(
        tmp_path,
        docspec,
        con,
        "survey_odd_offices",
        (
            "survey_unmarked_numbers",
            "survey_ways_of_voting",
            "survey_numbers",
            "survey_place_codes",
            "survey_answers",
            "survey_limits",
            "survey_lists",
            "county_deaths",
        ),
    )
    print(f"survey_odd_offices pool_reserved_peak={max(peaks)}")
    assert {r[1] for r in rows} == {
        "voters_left_over",
        "far_below_usual",
        "total_below_a_part",
        "above_its_limit",
        "voters_as_places",
        "not_overseas_voters",
        "mail_ballots_as_overseas",
        "nobody_removed",
        "more_than_the_voters",
        "counts_other_voters",
        "voters_twice",
        "everyone_on_election_day",
        "mail_swap_reciprocal",
        "remov_death_above_deaths",
        "remov_death_swapped",
        "too_many_machines",
        "code_as_number",
        "a_fraction",
        "part_is_the_total",
    }
    assert {r[-1] for r in rows} == {True, False}
    keys = {(r[4], r[0].split("|")[2], r[1], r[2]) for r in rows}
    tbp_clear = {(r[0].split("|")[2], r[2]): r[8] for r in rows if r[1] == "total_below_a_part"}
    assert tbp_clear == {("01", "remov_tot"): True, ("01", "confnotc_tot"): False}
    assert {
        ("FB", "01", "far_below_usual", "reg_tot"),
        ("LM", "01", "above_its_limit", "mail_rej_tot"),
        ("LM", "01", "above_its_limit", "turnout_uocava"),
        ("LM", "01", "above_its_limit", "turnout_tot"),
        ("PV", "06", "above_its_limit", "prov_countfull"),
        ("LO", "04", "part_is_the_total", "remov_novote"),
        ("DT", "90005", "remov_death_swapped", "remov_death"),
        ("DT", "90006", "remov_death_swapped", "remov_death"),
    } <= keys
    assert not any(r[4] == "FB" and r[1] == "far_below_usual" and r[2] == "mail_ret" for r in rows)
    assert ("LM", "01", "above_its_limit", "count_tot") not in keys
    assert ("LM", "02", "above_its_limit", "turnout_tot") not in keys
    assert ("LO", "05", "part_is_the_total", "turnout_mail") not in keys
    assert not any(r[4] == "DL" and r[1] == "remov_death_swapped" for r in rows)


def _extract_cte_body(sql: str, cte_name: str) -> str | None:
    match = re.search(rf"\b{re.escape(cte_name)}\s+as\s*\(", sql)
    if match is None:
        return None
    depth, idx = 1, match.end()
    while idx < len(sql) and depth > 0:
        depth += (sql[idx] == "(") - (sql[idx] == ")")
        idx += 1
    assert depth == 0, f"unbalanced parentheses in {cte_name} CTE"
    return sql[match.end() : idx - 1]


def _find_twin_anti_patterns(sql_by_name: dict[str, str]) -> list[str]:
    issues: list[str] = []
    join_unmarked = re.compile(r"\bleft\s+join\s+survey_unmarked_numbers\b")
    join_usual = re.compile(r"\bleft\s+join\s+survey_usual_numbers\b")
    join_place_codes = re.compile(r"\bjoin\s+survey_place_codes\b")
    unfiltered_median = re.compile(r"\bmedian\s*\(\s*number\s*\)")
    sum_over = re.compile(r"\bsum\s*\([^;]*?\)\s*over\s*\(", re.DOTALL)

    for name, raw_sql in sql_by_name.items():
        sql = _strip_sql_comments(raw_sql)
        if join_unmarked.search(sql):
            issues.append(f"{name}: LEFT JOIN survey_unmarked_numbers")
        if join_usual.search(sql):
            issues.append(f"{name}: LEFT JOIN survey_usual_numbers")
        if name == "survey_odd_offices":
            usual_body = _extract_cte_body(sql, "usual")
            if usual_body and unfiltered_median.search(usual_body) and "where" not in usual_body:
                issues.append(f"{name}: unfiltered median(number) in usual CTE")
        if name == "survey_proven_totals":
            listed_body = _extract_cte_body(sql, "listed")
            if listed_body and sum_over.search(listed_body):
                issues.append(f"{name}: listed sum(...) OVER (...) window CTE")
        for block in _extract_exists_blocks(sql):
            if join_place_codes.search(block):
                issues.append(f"{name}: correlated JOIN survey_place_codes in EXISTS")
    return issues


def test_twin_sql_avoids_full_table_build_side_anti_patterns() -> None:
    """Structural guards block regression to 8M-row hash-join build sides or window bloat."""
    sql_by_name = {name: (HERE / f"{name}.sql").read_text(encoding="utf-8") for name in TWIN_TABLES}
    assert _find_twin_anti_patterns(sql_by_name) == []

    planted = {
        "survey_broken_lists": "SELECT * FROM survey_numbers LEFT JOIN survey_unmarked_numbers ON true",
        "survey_proven_totals": (
            "WITH listed AS (SELECT coalesce(x, 0), sum(part.number) OVER (PARTITION BY x) FROM t) "
            "SELECT * FROM listed"
        ),
        "survey_odd_offices": (
            "WITH usual AS (SELECT office_code, median(number) FROM numbers GROUP BY office_code) "
            "SELECT * FROM usual"
        ),
    }
    issues = _find_twin_anti_patterns(planted)
    assert any("LEFT JOIN survey_unmarked_numbers" in msg for msg in issues)
    assert any("unfiltered median(number)" in msg for msg in issues)
    assert any("listed sum(...) OVER (...)" in msg for msg in issues)
