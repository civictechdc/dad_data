"""Focused unit tests for answers that don't count as missing in both transparency scorecards.

Covers DuckDB execution and DocSpec DataFusion parity across all seven edge cases:
1. `prov_oth` genuinely blank (`t.prov_oth IS NULL AND s.prov_oth IS NULL`)
2. `prov_oth = -77` (2020 valid skip)
3. `prov_oth = -5` (Wave 1A preserved negative anomaly in `timeseries`)
4. `lost_answer_errors` containing `variable = 'prov_oth'` (no double subtraction)
5. `filled_in_answers` for a Maine town (including `-99999` sentinel parity)
6. Maine `UOCAVA-ME` (`FIPSCode = '23'`) excluded from the statewide Section B `filled_in` rule
   (EAC 2024 Report Table 6 "except UOCAVA-ME"), keeping `fpca_rej_tot = -99` in `n_not_available`
7. Kalawao-style `n_applicable = 0` office where every question is `filled_in`
   (`reported_of_applicable_share IS NULL` and `completeness_tier IS NULL`)
"""

from collections import Counter
import json
from pathlib import Path
import shutil

from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_tables import _duck_answer_sql, add_functions
from test_answers import run_docspec

import answers

SCORECARD_TABLES = ("transparency_scorecard_jurisdiction", "transparency_scorecard_state")
QUESTIONS = (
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
)
SENTINELS = {-99999: "not_available", -99: "not_available", -88: "not_applicable"}
SENTINELS |= {-77: "valid_skip", -66: "not_asked"}

SECTION_B_QUESTIONS = {
    "trans_tot",
    "retrn_tot",
    "count_tot",
    "rej_tot",
    "rej_late_tot",
    "rej_sign_tot",
    "fpca_rej_tot",
}
UOCAVA_ME_OVERRIDES = {
    q: -99 for q in QUESTIONS if q not in SECTION_B_QUESTIONS and q != "turnout_tot"
} | {"fpca_rej_tot": -99}
KALAWAO_OVERRIDES = dict.fromkeys(QUESTIONS, -99)

# Offices across distinct (Year, State_Abbr) pairs so both jurisdiction and state tables isolate each case:
# - (2022, WY): genuinely blank `prov_oth` + one other blank (`turnout_tot`)
# - (2020, WY): 2020 valid skip (`prov_oth = -77`)
# - (2022, ND): Wave 1A preserved negative anomaly (`prov_oth = -5`)
# - (2024, SD): genuinely blank `prov_oth` + `turnout_tot` blank, with `prov_oth` in `lost_answer_errors`
# - (2024, ME): Maine town (two filled-in cells using -99 and -99999 + one genuine -99) AND
#   UOCAVA-ME (FIPSCode='23', 34 non-Section-B items filled in, fpca_rej_tot=-99 NOT excused by statewide rule)
# - (2024, HI): Kalawao-style n_applicable=0 (all 42 filled in) alongside Maui (all 42 reported)
CASES = (
    (
        "blank_other",
        2022,
        "WY",
        "Wyoming",
        "5600100000",
        "56001",
        {"turnout_tot": None, "prov_oth": None},
    ),
    ("valid_skip", 2020, "WY", "Wyoming", "5600100000", "56001", {"prov_oth": -77}),
    ("negative_anomaly", 2022, "ND", "North Dakota", "3800100000", "38001", {"prov_oth": -5}),
    (
        "lost_other",
        2024,
        "SD",
        "South Dakota",
        "4600100000",
        "46001",
        {"turnout_tot": None, "prov_oth": None},
    ),
    (
        "filled_in",
        2024,
        "ME",
        "Maine",
        "2300102060",
        "23001",
        {"pworker_tot": -99, "trans_tot": -99, "rej_tot": -99999, "fpca_rej_tot": 0},
    ),
    (
        "UOCAVA-ME",
        2024,
        "ME",
        "Maine",
        "23",
        None,
        UOCAVA_ME_OVERRIDES,
    ),
    (
        "KALAWAO COUNTY",
        2024,
        "HI",
        "Hawaii",
        "1500500000",
        "15005",
        KALAWAO_OVERRIDES,
    ),
    (
        "MAUI COUNTY",
        2024,
        "HI",
        "Hawaii",
        "1500900000",
        "15009",
        {},
    ),
)


def _write_synthetic_inputs(folder: Path) -> Path:
    """Write minimal parquet inputs + synthetic `upstream_errata.parquet` for all five cases."""
    external = folder / "external"
    external.mkdir(parents=True, exist_ok=True)

    offices = []
    for label, year, state, state_full, fips, county_fips, overrides in CASES:
        row = {
            "eavs_row_id": f"{year}|{fips}",
            "Year": year,
            "State_Abbr": state,
            "State_Full": state_full,
            "FIPSCode": fips,
            "county_fips": county_fips,
            "Jurisdiction_Name": label,
        }
        row |= dict.fromkeys(QUESTIONS, 10)
        row |= overrides
        offices.append(row)

    ts_cols = answers.SOURCES["timeseries"]["columns"]
    ts_schema = pa.schema(
        [
            (
                col,
                pa.int64() if kind == "year" else pa.float64() if kind == "number" else pa.string(),
            )
            for col, kind in ts_cols.items()
        ]
    )
    # In Wave 1A timeseries, sentinel codes (-99/-88/-77/-66/-99999) are NULL in `timeseries`
    # and preserved in `survey_final_answers` -> `timeseries_codes`, whereas non-sentinel
    # negative anomalies (like `-5`) stay in `timeseries` and are NOT in `timeseries_codes`.
    ts_rows = []
    for office in offices:
        kept = {}
        for col, kind in ts_cols.items():
            val = office.get(col)
            if kind == "number":
                kept[col] = None if (val is None or val in SENTINELS) else float(val)
            else:
                kept[col] = val
        ts_rows.append(kept)
    pq.write_table(pa.Table.from_pylist(ts_rows, schema=ts_schema), external / "timeseries.parquet")

    id_cols = ("eavs_row_id", "Year", "State_Abbr", "FIPSCode", "Jurisdiction_Name")
    office_rows = [{"line": idx} | {k: o[k] for k in id_cols} for idx, o in enumerate(offices)]
    pq.write_table(pa.Table.from_pylist(office_rows), external / "survey_offices.parquet")

    final_rows = [
        {"question": q, "line": idx, "answer": float(office[q])}
        for idx, office in enumerate(offices)
        for q in QUESTIONS
        if office[q] is not None
    ]
    pq.write_table(pa.Table.from_pylist(final_rows), external / "survey_final_answers.parquet")

    counts: Counter[tuple[tuple[int, str, str], str]] = Counter()
    for office in offices:
        for q in QUESTIONS:
            val = office[q]
            key = (office["Year"], office["State_Abbr"], q)
            counts[key, "total_jurisdictions"] += 1
            if val is None:
                bucket = "blank"
            elif val in SENTINELS:
                bucket = SENTINELS[val]
            elif val < 0:
                bucket = "negative_anomaly"
            else:
                bucket = "reported"
            counts[key, bucket] += 1
    buckets = (
        "total_jurisdictions",
        "reported",
        "not_available",
        "not_applicable",
        "valid_skip",
        "not_asked",
        "negative_anomaly",
        "blank",
    )
    missing_rows = [
        {"Year": y, "State_Abbr": st, "variable": var}
        | {b: counts[(y, st, var), b] for b in buckets}
        for (y, st, var) in sorted({k for k, _ in counts})
    ]
    pq.write_table(pa.Table.from_pylist(missing_rows), external / "survey_missing_answers.parquet")

    errata_path = folder / "synthetic_upstream_errata.parquet"
    errata_rows = [
        {
            "erratum_id": "SD_2024_PROV_OTH_LOST",
            "state_abbr": "SD",
            "years": "2024",
            "scope": "jurisdiction",
            "places": "4600100000",
            "marks": "answers_lost",
            "basis": "contradiction",
            "affected_columns": "prov_oth",
            "evidence_summary": "Synthetic test erratum for lost prov_oth.",
        },
        {
            "erratum_id": "ME_2024_OVERSEAS_FILLED_IN",
            "state_abbr": "ME",
            "years": "2024",
            "scope": "statewide",
            "places": None,
            "marks": "filled_in",
            "basis": "contradiction",
            "affected_columns": "count_*;fpca_*;fwab_*;rej_*;retrn_*;trans_*;uocv_*",
            "evidence_summary": "Synthetic test erratum for Maine town Section B answers filled in by the form.",
        },
        {
            "erratum_id": "ME_2024_OVERSEAS_OFFICE_FILLED_IN",
            "state_abbr": "ME",
            "years": "2024",
            "scope": "jurisdiction",
            "places": "23",
            "marks": "filled_in",
            "basis": "contradiction",
            "affected_columns": (
                "confnotc_*;drenovvpat_*;dropbox_*;epb_*;mail_*;prov_*;pworker_*;reg_*;regist_*;"
                "remov_*;sdr_*;turnout_*"
            ),
            "evidence_summary": "Synthetic test erratum for UOCAVA-ME non-Section-B answers filled in by the form.",
        },
        {
            "erratum_id": "HI_2024_KALAWAO_FILLED_IN",
            "state_abbr": "HI",
            "years": "2024",
            "scope": "jurisdiction",
            "places": "1500500000",
            "marks": "filled_in",
            "basis": "contradiction",
            "affected_columns": "*",
            "evidence_summary": "Synthetic test erratum for Kalawao County answers filled in by the form.",
        },
    ]
    pq.write_table(pa.Table.from_pylist(errata_rows), errata_path)
    return errata_path


def _row_key(table: str, row: dict) -> tuple:
    if table == "transparency_scorecard_jurisdiction":
        return (row["Year"], row["State_Abbr"], row["FIPSCode"])
    return (row["Year"], row["State_Abbr"])


def _build_duckdb(folder: Path, errata_path: Path) -> dict[str, dict[tuple, dict]]:
    con = duckdb.connect()
    add_functions(con, "proportion", "completeness_tier")
    con.execute("CREATE MACRO array_has(arr, val) AS list_contains(arr, val)")
    con.execute("CREATE MACRO string_to_array(text, sep) AS string_split(text, sep)")
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    external = folder / "external"
    for source in (
        "timeseries",
        "survey_offices",
        "survey_final_answers",
        "survey_missing_answers",
    ):
        con.read_parquet(str(external / f"{source}.parquet")).create_view(source)
    con.read_parquet(str(errata_path)).create_view("upstream_errata")

    for helper in (
        "scorecard_questions",
        "timeseries_codes",
        "lost_answer_errors",
        "filled_in_answers",
    ):
        con.execute(f"CREATE TABLE {helper} AS {_duck_answer_sql(helper)}")
    for table in SCORECARD_TABLES:
        con.execute(f"CREATE TABLE {table} AS {_duck_answer_sql(table)}")

    result = {}
    for table in SCORECARD_TABLES:
        rows = (
            con.sql(f'SELECT * FROM {table} ORDER BY "Year", "State_Abbr"')
            .to_arrow_table()
            .to_pylist()
        )
        result[table] = {_row_key(table, r): r for r in rows}
    return result


def _build_docspec(
    home: Path, errata_path: Path
) -> tuple[dict[str, dict[tuple, dict]], dict[str, Path]]:
    data, out, work = home / "data", home / "out", home / "work"
    job = answers.job(data, out, work, list(SCORECARD_TABLES), allow_missing=True)
    replaced = False
    for inp in job["inputs"]:
        if inp["name"] == "upstream_errata_file_0":
            inp["path"] = str(errata_path)
            replaced = True
    assert replaced, "upstream_errata_file_0 input not found in DocSpec job"
    (work / "job.json").write_text(json.dumps(job), encoding="utf-8")
    run_docspec(work / "job.json")
    tables = {}
    paths = {}
    for table in SCORECARD_TABLES:
        path = out / f"{table}.parquet"
        paths[table] = path
        rows = pq.read_table(path).to_pylist()
        tables[table] = {_row_key(table, r): r for r in rows}
    return tables, paths


def _assert_scorecard_expectations(built: dict[str, dict[tuple, dict]]) -> None:
    jur = built["transparency_scorecard_jurisdiction"]
    state = built["transparency_scorecard_state"]

    # Case (a): prov_oth genuinely blank (plus turnout_tot genuinely blank -> 2 blanks total, 1 blank_other)
    j = jur[2022, "WY", "5600100000"]
    assert (j["n_asked"], j["n_reported"], j["n_blank"], j["n_blank_other"], j["n_applicable"]) == (
        42,
        40,
        2,
        1,
        41,
    )
    assert j["blank_and_anomaly_share"] == pytest.approx(2 / 42)
    assert j["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 41)
    assert j["reported_of_applicable_share"] == pytest.approx(40 / 41)

    s = state[2022, "WY"]
    assert (
        s["asked_cells"],
        s["reported"],
        s["blank"],
        s["negative_anomaly"],
        s["blank_other"],
        s["applicable_cells"],
    ) == (
        42,
        40,
        2,
        0,
        1,
        41,
    )
    assert s["blank_and_anomaly_share"] == pytest.approx(2 / 42)
    assert s["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 41)
    assert s["reported_of_applicable_share"] == pytest.approx(40 / 41)

    # Case (b): prov_oth = -77 (2020 valid skip) -> blank_other = 0
    j = jur[2020, "WY", "5600100000"]
    assert (
        j["n_asked"],
        j["n_valid_skip"],
        j["n_blank"],
        j["n_blank_other"],
        j["n_applicable"],
    ) == (42, 1, 0, 0, 41)
    assert j["blank_and_anomaly_share"] == pytest.approx(0.0)
    assert j["blank_and_anomaly_of_applicable_share"] == pytest.approx(0.0)

    s = state[2020, "WY"]
    assert (
        s["asked_cells"],
        s["valid_skip"],
        s["blank"],
        s["blank_other"],
        s["applicable_cells"],
    ) == (42, 1, 0, 0, 41)
    assert s["blank_and_anomaly_share"] == pytest.approx(0.0)
    assert s["blank_and_anomaly_of_applicable_share"] == pytest.approx(0.0)

    # Case (c): prov_oth = -5 (Wave 1A preserved negative anomaly) -> blank_other = 0, still counted as applicable & anomaly
    j = jur[2022, "ND", "3800100000"]
    assert (j["n_asked"], j["n_reported"], j["n_blank"], j["n_blank_other"], j["n_applicable"]) == (
        42,
        41,
        1,
        0,
        42,
    )
    assert j["blank_and_anomaly_share"] == pytest.approx(1 / 42)
    assert j["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 42)

    s = state[2022, "ND"]
    assert (
        s["asked_cells"],
        s["reported"],
        s["blank"],
        s["negative_anomaly"],
        s["blank_other"],
        s["applicable_cells"],
    ) == (
        42,
        41,
        0,
        1,
        0,
        42,
    )
    assert s["blank_and_anomaly_share"] == pytest.approx(1 / 42)
    assert s["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 42)

    # Case (d): lost_answer_errors containing prov_oth -> blank_other decremented to 0, no double subtraction
    j = jur[2024, "SD", "4600100000"]
    assert (
        j["n_not_asked"],
        j["n_asked"],
        j["n_blank"],
        j["n_blank_other"],
        j["n_applicable"],
    ) == (1, 41, 1, 0, 41)
    assert j["blank_and_anomaly_share"] == pytest.approx(1 / 41)
    assert j["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 41)
    assert j["reported_of_applicable_share"] == pytest.approx(40 / 41)

    s = state[2024, "SD"]
    assert (
        s["not_asked"],
        s["asked_cells"],
        s["blank"],
        s["blank_other"],
        s["applicable_cells"],
    ) == (1, 41, 1, 0, 41)
    assert s["blank_and_anomaly_share"] == pytest.approx(1 / 41)
    assert s["blank_and_anomaly_of_applicable_share"] == pytest.approx(1 / 41)
    assert s["reported_of_applicable_share"] == pytest.approx(40 / 41)

    # Case (e): Maine town — the two answers filled in by the form (-99 and -99999) don't apply;
    # the town's own pworker_tot=-99 still counts as not_available.
    j = jur[2024, "ME", "2300102060"]
    assert (
        j["n_reported"],
        j["n_not_available"],
        j["n_not_applicable"],
        j["n_filled_in"],
        j["n_applicable"],
    ) == (39, 1, 2, 2, 40)
    assert j["reported_of_applicable_share"] == pytest.approx(39 / 40)

    # Case (f): UOCAVA-ME (FIPSCode='23') is excluded from statewide ME_2024_OVERSEAS_FILLED_IN,
    # so fpca_rej_tot=-99 stays in n_not_available while 34 non-Section-B items are in n_filled_in.
    uocava = jur[2024, "ME", "23"]
    assert (
        uocava["n_reported"],
        uocava["n_not_available"],
        uocava["n_not_applicable"],
        uocava["n_filled_in"],
        uocava["n_applicable"],
    ) == (7, 1, 34, 34, 8)
    assert uocava["reported_of_applicable_share"] == pytest.approx(7 / 8)
    assert uocava["not_available_of_applicable_share"] == pytest.approx(1 / 8)

    s = state[2024, "ME"]
    assert (
        s["jurisdictions"],
        s["reported"],
        s["not_available"],
        s["not_applicable"],
        s["filled_in"],
        s["applicable_cells"],
    ) == (2, 46, 2, 36, 36, 48)
    assert s["reported_of_applicable_share"] == pytest.approx(46 / 48)

    # Case (g): Kalawao-style n_applicable = 0 row (all 42 questions filled in by the form).
    kalawao = jur[2024, "HI", "1500500000"]
    assert (
        kalawao["n_reported"],
        kalawao["n_not_available"],
        kalawao["n_not_applicable"],
        kalawao["n_filled_in"],
        kalawao["n_applicable"],
    ) == (0, 0, 42, 42, 0)
    assert kalawao["reported_of_applicable_share"] is None
    assert kalawao["not_available_of_applicable_share"] is None
    assert kalawao["completeness_tier"] is None

    maui = jur[2024, "HI", "1500900000"]
    assert (maui["n_reported"], maui["n_filled_in"], maui["n_applicable"]) == (42, 0, 42)
    assert maui["reported_of_applicable_share"] == pytest.approx(1.0)
    assert maui["completeness_tier"] == "high"

    hi = state[2024, "HI"]
    assert (
        hi["jurisdictions"],
        hi["reported"],
        hi["not_available"],
        hi["not_applicable"],
        hi["filled_in"],
        hi["applicable_cells"],
    ) == (2, 42, 0, 42, 42, 42)
    assert hi["reported_of_applicable_share"] == pytest.approx(1.0)
    assert hi["completeness_tier"] == "high"

    assert {
        built_row["n_filled_in"] for key, built_row in jur.items() if key[1] not in ("ME", "HI")
    } == {0}


def test_scorecards_blank_other_duckdb(tmp_path: Path) -> None:
    errata_path = _write_synthetic_inputs(tmp_path / "data")
    duck_built = _build_duckdb(tmp_path / "data", errata_path)
    _assert_scorecard_expectations(duck_built)


def test_scorecards_blank_other_docspec_parity(tmp_path: Path) -> None:
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")

    errata_path = _write_synthetic_inputs(tmp_path / "data")
    duck_built = _build_duckdb(tmp_path / "data", errata_path)
    docspec_built, paths = _build_docspec(tmp_path, errata_path)
    _assert_scorecard_expectations(docspec_built)

    for table in SCORECARD_TABLES:
        assert duck_built[table].keys() == docspec_built[table].keys()
        for key in duck_built[table]:
            assert duck_built[table][key] == pytest.approx(docspec_built[table][key])

    # Every ODCS contract rule (including cross-table `adds_up_jurisdictions`) passes except minimum `row_count`.
    datasets = []
    for table in SCORECARD_TABLES:
        contract = json.loads(answers.CONTRACTS[table].read_text(encoding="utf-8"))["schema"][0]
        contract |= {"alias": table, "properties": answers.contract_columns(table)}
        datasets.append(contract)
    report = evaluate_catalog_quality(
        {"datasets": datasets}, parquet_map=paths, include_join_metrics=True
    )
    assert report["rules_checked"] > 0
    assert report["unmapped_count"] == 0
    unexpected = [v for v in report["violations"] if v["rule_id"] != "row_count"]
    assert unexpected == []
