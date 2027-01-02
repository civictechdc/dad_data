"""Tests for planted-error audit-table coverage in `scripts/run_check_tests.py`."""

from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load_harness() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_check_tests", ROOT / "scripts" / "run_check_tests.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_evaluate_audit_tables_covers_all_three_survey_audit_tables_deterministically() -> None:
    mod = _load_harness()
    r1 = mod.evaluate_audit_tables(seed=mod.DEFAULT_SEED, run_date="2026-12-28")
    r2 = mod.evaluate_audit_tables(seed=mod.DEFAULT_SEED, run_date="2026-12-28")
    r_alt = mod.evaluate_audit_tables(seed=20270101, run_date="2026-12-28")

    assert r1 == r2
    assert r1["planted"] == 22
    assert r1["caught"] == 22
    assert r1["recall"] == 1.0
    assert r1["controls"] == 6
    assert r1["false_positives"] == 0
    assert r_alt["caught"] == r_alt["planted"] == 22
    assert r_alt["false_positives"] == 0

    tables = r1["tables"]
    assert set(tables) == {
        "survey_inconsistent_numbers",
        "survey_unanswered_numbers",
        "survey_unusual_numbers",
    }
    for name, report in tables.items():
        assert report["caught"] == report["planted"], f"{name}: {report['checks']}"
        assert report["false_positives"] == 0, f"{name}: {report['control_results']}"
        assert all(report["checks"].values()), f"{name}: {report['checks']}"
        assert all(report["control_results"].values()), f"{name}: {report['control_results']}"


def test_evaluate_checks_includes_audit_table_summary_and_cli_mode(
    tmp_path: Path, capsys: Any
) -> None:
    mod = _load_harness()
    checks = mod.evaluate_checks(seed=mod.DEFAULT_SEED)
    assert checks["audit_tables_planted"] == 22
    assert checks["audit_tables_caught"] == 22
    assert checks["audit_tables_controls"] == 6
    assert checks["audit_tables_false_positives"] == 0

    csv_out = tmp_path / "audit.csv"
    rc = mod.main(
        ["--mode", "audit-tables", "--seed", str(mod.DEFAULT_SEED), "--write-csv", str(csv_out)]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["planted"] == 22
    assert parsed["caught"] == 22
    assert parsed["false_positives"] == 0

    with csv_out.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert "tables" not in rows[0]
    assert int(rows[0]["planted"]) == 22
    assert int(rows[0]["survey_inconsistent_numbers_caught"]) == 8
    assert int(rows[0]["survey_unanswered_numbers_caught"]) == 7
    assert int(rows[0]["survey_unusual_numbers_caught"]) == 7
    assert all(not v.startswith("{") for v in rows[0].values())


def test_compile_audit_sql_rewrites_nested_named_structs_and_rejects_unbalanced(
    tmp_path: Path,
) -> None:
    import duckdb
    import pytest

    from scripts.audit_table_checks import _insert_sparse, compile_audit_sql

    good = tmp_path / "good.sql"
    good.write_text(
        "-- comment mentioning named_struct('ignored', 1\n"
        "SELECT make_array({each number in timeseries: "
        "named_struct('q', '$c', 'inner', named_struct('v', CAST(coalesce(t.$c, 0) AS DOUBLE)))})",
        encoding="utf-8",
    )
    compiled = compile_audit_sql(good, ("regist_tot", "turnout_tot"))
    assert (
        "list_value({'q': 'regist_tot', 'inner': {'v': CAST(coalesce(t.regist_tot, 0) AS DOUBLE)}}"
        in compiled
    )
    assert "named_struct" not in compiled

    bad = tmp_path / "bad.sql"
    bad.write_text("SELECT named_struct('q', 'x'", encoding="utf-8")
    with pytest.raises(ValueError, match="Unbalanced named_struct"):
        compile_audit_sql(bad, ())

    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE t (id VARCHAR, a DOUBLE)")
        with pytest.raises(ValueError, match="Unknown columns for t: \\['bogus'\\]"):
            _insert_sparse(con, "t", ("r1",), ("a",), {"bogus": 1.0})
    finally:
        con.close()


def test_survey_rules_synthetic_is_deterministic_and_runs_real_sql() -> None:
    from scripts.survey_check_harness import evaluate_survey_rules_synthetic

    r1 = evaluate_survey_rules_synthetic(seed=20270101, run_date="2027-01-01", git_sha="deadbeef")
    r2 = evaluate_survey_rules_synthetic(seed=20270101, run_date="2027-01-01", git_sha="deadbeef")
    assert r1 == r2
    assert r1["corpus_mode"] == "synthetic_fixture"
    assert r1["rule_tables"] == 26
    assert r1["rules_checked"] == 35
    assert r1["planted"] == 12
    assert 9 <= r1["caught"] < r1["planted"], r1["by_class"]
    assert r1["by_class"]["part_exceeds_total"]["caught"] == 1
    assert r1["by_class"]["list_sum_mismatch"]["caught"] == 1
    assert r1["by_class"]["turnout_vs_votes_mismatch"]["caught"] == 1
    assert r1["by_class"]["copy_prior_year"]["caught"] == 1
    assert r1["by_class"]["neighbor_row_swap"]["caught"] == 1
    assert r1["by_class"]["negative_nonsentinel"]["caught"] == 1
    assert r1["by_class"]["zero_with_positive_parts"]["caught"] == 1
    assert r1["by_class"]["plausible_small_error"]["caught"] == 0
    assert r1["shock_cases"] == 4
    assert 0 <= r1["shock_false_positives"] <= r1["shock_cases"]
    assert r1["shock_fp_rate"] == round(r1["shock_false_positives"] / r1["shock_cases"], 4)
    assert r1["shock_positive_control_caught"] >= 1
    serialized = json.dumps(r1)
    for forbidden in ("/Users/", "/home/", "~/"):
        assert forbidden not in serialized


def test_voter_weighted_recall_and_shock_fp_math() -> None:
    from scripts.survey_check_engine import ShockCase, SurveyPlantedCase, summarize_benchmark

    cases = [
        SurveyPlantedCase(
            case_id="big_caught",
            error_class="part_exceeds_total",
            eavs_row_id="2024|OH|3904900000|FRANKLIN|1",
            state_abbr="OH",
            year=2024,
            office_code="3904900000",
            place_id="39049",
            county_fips="39049",
            office_name="FRANKLIN",
            stratum="large",
            voters=100_000,
            questions=("mail_rej_late",),
        ),
        SurveyPlantedCase(
            case_id="small_missed",
            error_class="plausible_small_error",
            eavs_row_id="2024|IA|1900100000|ADAIR|1",
            state_abbr="IA",
            year=2024,
            office_code="1900100000",
            place_id="19001",
            county_fips="19001",
            office_name="ADAIR",
            stratum="small",
            voters=500,
            questions=("mail_rej_late",),
        ),
    ]
    shocks = [
        ShockCase("s1", "universal_mail_adoption", "IA", 2020, 12, "Universal mail"),
        ShockCase("s2", "early_voting_expansion", "KS", 2022, 12, "Early voting"),
        ShockCase("s3", "county_growth_boom", "NE", 2022, 10, "Growth"),
    ]
    summary = summarize_benchmark(
        run_date="2027-01-01",
        seed=42,
        git_sha="abc12345",
        corpus_mode="synthetic_fixture",
        rule_tables=26,
        rules_checked=35,
        planted_cases=cases,
        caught_map={"big_caught": ["survey_odd_offices.number_can_be_right"], "small_missed": []},
        shock_cases=shocks,
        shock_fp_map={
            "s1": ["survey_traded_questions.questions_have_not_traded"],
            "s2": [],
            "s3": [],
        },
    )
    assert summary["unweighted_recall"] == 0.5
    assert summary["voter_weighted_recall"] == round(100_000 / 100_500, 4)
    assert summary["large_recall"] == 1.0
    assert summary["small_recall"] == 0.0
    assert summary["shock_cases"] == 3
    assert summary["shock_false_positives"] == 1
    assert summary["shock_fp_rate"] == round(1 / 3, 4)


def test_cli_synthetic_survey_preserves_legacy_rows_and_writes_clean_csv(
    tmp_path: Path, capsys: Any
) -> None:
    mod = _load_harness()
    csv_out = tmp_path / "check_tests.csv"
    csv_out.write_text("date,planted,caught\n2026-12-26,50,39\n", encoding="utf-8")

    rc = mod.main(
        [
            "--mode",
            "synthetic-survey",
            "--seed",
            "20270101",
            "--date",
            "2027-01-01",
            "--git-sha",
            "abc12345",
            "--write-csv",
            str(csv_out),
            "--append",
        ]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["git_sha"] == "abc12345"

    raw_text = csv_out.read_text(encoding="utf-8")
    for forbidden in ("/Users/", "/home/", "~/"):
        assert forbidden not in raw_text

    with csv_out.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2
    assert rows[0]["date"] == "2026-12-26"
    assert rows[0]["corpus_mode"] == "legacy_unscripted"
    assert rows[1]["date"] == "2027-01-01"
    assert rows[1]["corpus_mode"] == "synthetic_fixture"
    assert int(rows[1]["rules_checked"]) == 35
    assert rows[1]["git_sha"] == "abc12345"


def test_committed_check_tests_csv_has_reproducible_provenance_and_no_leaks() -> None:
    path = ROOT / "answers" / "assets" / "check_tests.csv"
    text = path.read_text(encoding="utf-8")
    for forbidden in ("/Users/", "/home/", "~/"):
        assert forbidden not in text

    with path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) >= 2
    latest = rows[-1]
    planted = int(latest["planted"])
    caught = int(latest["caught"])
    shock_cases = int(latest["shock_cases"])
    shock_fp = int(latest["shock_false_positives"])

    assert latest["corpus_mode"] == "real_eavs_survey"
    assert latest["git_sha"] and latest["git_sha"] != "unknown"
    assert int(latest["seed"]) > 0
    assert int(latest["rule_tables"]) >= 26
    assert int(latest["rules_checked"]) >= 35
    assert planted >= 50
    assert 0 < caught <= planted
    assert float(latest["unweighted_recall"]) == round(caught / planted, 4)
    assert 0.0 <= float(latest["voter_weighted_recall"]) <= 1.0
    assert shock_cases >= 5
    assert 0 <= shock_fp <= shock_cases
    assert float(latest["shock_fp_rate"]) == round(shock_fp / shock_cases, 4)


def test_survey_corrections_matches_contract_wildcard_semantics(tmp_path: Path) -> None:
    """B1 regression: `survey_corrections` matches `sources/survey_corrections.json` LIKE patterns."""
    import duckdb

    from scripts.survey_check_engine import load_repo_csv_contracts

    corr = tmp_path / "corrections.csv"
    corr.write_text(
        "year,state_abbr,level,fipscode,jurisdiction_name,canonical_geo_id,cause,action,columns,correct_value,erratum_id\n"
        "2024,OH,row,3900100000,ADAMS,39001,size,blank,turnout_ed,,E_ED\n"
        "2024,OH,row,3900300000,ALLEN,39003,size,blank,regist_actv,,E_ACTV\n"
        "2024,OH,row,3900500000,ASHLAND,39005,size,blank,turnout_*,,E_TWILD\n"
        "2024,OH,row,3900700000,ASHTABULA,39007,size,blank,turnout_tot,,E_TTOT\n"
        "2024,OH,row,3900900000,ATHENS,39009,size,blank,regist_*,,E_RWILD\n"
        "2024,OH,row,3901100000,AUGLAIZE,39011,size,blank,regist_tot,,E_RTOT\n"
        "2024,OH,row,3901300000,BELMONT,39013,size,set,turnout_tot,5000,E_TSET\n",
        encoding="utf-8",
    )
    con = duckdb.connect()
    try:
        load_repo_csv_contracts(con, include_corrections=True, corrections_path=corr)
        got = {
            r[0]: (r[1], r[2])
            for r in con.execute(
                "SELECT erratum_id, registered_voters_wrong, ballots_wrong FROM survey_corrections"
            ).fetchall()
        }
    finally:
        con.close()

    assert got["E_ED"] == (False, False)
    assert got["E_ACTV"] == (False, False)
    assert got["E_TWILD"] == (False, True)
    assert got["E_TTOT"] == (False, True)
    assert got["E_RWILD"] == (True, False)
    assert got["E_RTOT"] == (True, False)
    assert got["E_TSET"] == (False, False)


def test_balanced_notice_scaling_and_collateral_shock_matching() -> None:
    """B2 & collateral-year FP regressions: notice scaling conserves both lists; shock matches adjacent years."""
    import duckdb

    from scripts.survey_check_engine import ShockCase, violation_matches_shock
    from scripts.survey_check_harness import _scale_balanced_notice_lists

    con = duckdb.connect()
    try:
        con.execute(
            "CREATE TABLE survey_numbers_clean (eavs_row_id VARCHAR, question VARCHAR, number DOUBLE)"
        )
        rid = "2024|AL|0100100000|AUTAUGA|1"
        rows = [
            (rid, "confnotc_tot", 1000.0),
            (rid, "confnotc_udeliv", 333.0),
            (rid, "confnotc_unret", 333.0),
            (rid, "confnotc_nochange", 334.0),
            (rid, "confrsn_moved", 400.0),
            (rid, "confrsn_novote", 350.0),
            (rid, "confrsn_undeliv", 250.0),
        ]
        con.executemany("INSERT INTO survey_numbers_clean VALUES (?, ?, ?)", rows)
        con.execute("CREATE TABLE survey_numbers AS SELECT * FROM survey_numbers_clean")
        _scale_balanced_notice_lists(con, rid, 2.37)
        vals = dict(con.execute("SELECT question, number FROM survey_numbers").fetchall())
    finally:
        con.close()

    assert vals["confnotc_tot"] == 2370.0
    assert vals["confnotc_udeliv"] + vals["confnotc_unret"] + vals["confnotc_nochange"] == 2370.0
    assert vals["confrsn_moved"] + vals["confrsn_novote"] + vals["confrsn_undeliv"] == 2370.0

    shock = ShockCase("s_ia", "universal_mail_adoption", "IA", 2020, 68, "Universal mail")
    assert violation_matches_shock({"State_Abbr": "IA", "Year": 2022}, shock) is True
    assert violation_matches_shock({"eavs_row_id": "2018|IA|1900100000|ADAIR|1"}, shock) is True
    assert violation_matches_shock({"State_Abbr": "OH", "Year": 2020}, shock) is False


def test_town_votes_rule_fails_closed_without_town_vote_states() -> None:
    """B4 regression: `survey_town_votes` is omitted from rule counts unless a town-vote state is loaded."""
    from scripts.survey_check_engine import (
        REAL_BENCHMARK_STATES,
        TOWN_VOTE_STATES,
        active_detection_rules,
    )

    assert set(REAL_BENCHMARK_STATES) & TOWN_VOTE_STATES == {"RI"}
    no_town = active_detection_rules({"AL", "GA", "OH"}, include_external=True)
    with_ri = active_detection_rules({"AL", "GA", "RI"}, include_external=True)
    assert all(tbl != "survey_town_votes" for tbl, _ in no_town)
    assert any(tbl == "survey_town_votes" for tbl, _ in with_ri)
    assert len(no_town) == 27 and sum(len(r) for _, r in no_town) == 36
    assert len(with_ri) == 28 and sum(len(r) for _, r in with_ri) == 37


def test_state_files_rule_gated_by_state_file_states() -> None:
    """P0 #1: `survey_state_files` only activates when at least one of the 14 state-file states is loaded."""
    from scripts.survey_check_engine import STATE_FILE_STATES, active_detection_rules

    assert STATE_FILE_STATES == frozenset(
        {"AL", "CA", "CO", "CT", "ID", "IN", "MD", "MN", "NC", "NE", "NJ", "TX", "UT", "WA"}
    )
    ri_only = active_detection_rules({"RI"}, include_external=True)
    assert all(tbl != "survey_state_files" for tbl, _ in ri_only)
    assert any(tbl == "survey_town_votes" for tbl, _ in ri_only)
    assert len(ri_only) == 27 and sum(len(r) for _, r in ri_only) == 36

    non_ext_states = active_detection_rules({"OH", "PA"}, include_external=True)
    assert all(tbl not in {"survey_state_files", "survey_town_votes"} for tbl, _ in non_ext_states)
    assert len(non_ext_states) == 26 and sum(len(r) for _, r in non_ext_states) == 35


def _build_single_state_ri_db(con: Any, *, populate_ri_votes: bool) -> None:
    """Construct an offline RI-only synthetic EAVS database (no `STATE_FILE_STATES` tables)."""
    from scripts.survey_check_engine import build_synthetic_eavs_db

    build_synthetic_eavs_db(con, seed=20270101)
    for tbl in ("survey_numbers", "survey_numbers_clean", "survey_place_codes"):
        con.execute(f"DELETE FROM {tbl} WHERE split_part(eavs_row_id, '|', 2) != 'AL'")
        con.execute(f"UPDATE {tbl} SET eavs_row_id = replace(eavs_row_id, '|AL|', '|RI|')")
    for tbl in (
        "survey_spine",
        "counties",
        "census_places",
        "presidential_votes",
        "midterm_votes",
        "uf_vep_turnout",
    ):
        con.execute(f"DELETE FROM {tbl} WHERE \"State_Abbr\" != 'AL'")
        con.execute(f"UPDATE {tbl} SET \"State_Abbr\" = 'RI'")
    con.execute("UPDATE survey_spine SET eavs_row_id = replace(eavs_row_id, '|AL|', '|RI|')")

    con.execute(
        'CREATE TABLE ri_votes_by_town ("Year" BIGINT, town_name VARCHAR, votes BIGINT, '
        "election_day_votes BIGINT, early_votes BIGINT, mail_votes BIGINT)"
    )
    con.execute(
        'CREATE TABLE town_votes_2022 ("State_Abbr" VARCHAR, town_fips VARCHAR, votes BIGINT, blank_votes BIGINT)'
    )
    con.execute(
        'CREATE TABLE medsl_2024_official_precinct ("State_Abbr" VARCHAR, jurisdiction_fips VARCHAR, votes BIGINT)'
    )
    if populate_ri_votes:
        con.execute(
            """
            INSERT INTO ri_votes_by_town
            SELECT CAST(split_part(eavs_row_id, '|', 1) AS BIGINT) AS "Year",
              upper(split_part(eavs_row_id, '|', 4)) AS town_name,
              CAST(max(CASE WHEN question = 'turnout_tot' THEN number END) AS BIGINT) AS votes,
              CAST(max(CASE WHEN question = 'turnout_ed' THEN number END) AS BIGINT) AS election_day_votes,
              CAST(max(CASE WHEN question = 'turnout_ev' THEN number END) AS BIGINT) AS early_votes,
              CAST(max(CASE WHEN question = 'turnout_mail' THEN number END) AS BIGINT) AS mail_votes
            FROM survey_numbers
            GROUP BY 1, 2
            """
        )


def test_single_state_ri_gates_state_files_and_witnesses_town_votes() -> None:
    """RI-only positive control passes with `survey_state_files` gated off; empty `ri_votes_by_town` fails closed."""
    import pytest

    from scripts.survey_check_engine import open_bounded_duckdb, run_real_survey_checks

    con = open_bounded_duckdb()
    try:
        _build_single_state_ri_db(con, populate_ri_votes=True)
        _, rule_tables, rules_checked = run_real_survey_checks(con, include_external=True)
        assert rule_tables == 27
        assert rules_checked == 36
    finally:
        con.close()

    con_empty = open_bounded_duckdb()
    try:
        _build_single_state_ri_db(con_empty, populate_ri_votes=False)
        with pytest.raises(
            RuntimeError, match=r"Vacuous check table survey_town_votes: evaluated 0 rows"
        ):
            run_real_survey_checks(con_empty, include_external=True)
    finally:
        con_empty.close()


def test_vacuous_base_inputs_and_touched_states_fail_closed() -> None:
    """Planted 0-row base inputs and empty/unmatched `touched_states` fail closed."""
    import pytest

    from scripts.survey_check_engine import (
        build_synthetic_eavs_db,
        open_bounded_duckdb,
        run_real_survey_checks,
    )

    for empty_tbl, expected_vacuous in (
        ("survey_numbers", "survey_numbers"),
        ("survey_spine", "survey_counts"),
        ("survey_place_codes", "survey_place_codes"),
    ):
        con = open_bounded_duckdb()
        try:
            build_synthetic_eavs_db(con, seed=20270101)
            con.execute(f"DELETE FROM {empty_tbl}")
            with pytest.raises(
                RuntimeError, match=rf"Vacuous input table {expected_vacuous}: 0 rows"
            ):
                run_real_survey_checks(con, include_external=False)
        finally:
            con.close()

    con = open_bounded_duckdb()
    try:
        build_synthetic_eavs_db(con, seed=20270101)
        for bad_states in (set(), {"ZZ"}):
            with pytest.raises(RuntimeError, match=r"Vacuous touched_states.*matched 0 loaded"):
                run_real_survey_checks(con, include_external=False, touched_states=bad_states)

        _, rule_tables, rules_checked = run_real_survey_checks(
            con, include_external=False, touched_states={"OH"}
        )
        assert rule_tables == 26
        assert rules_checked == 35
    finally:
        con.close()
