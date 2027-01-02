"""Check Silver-to-Gold quality, district ballot counts and state archive coverage."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess

from ddk.contract_run import plan_tables
from ddk.core import load_project
from ddk.odcs_sql_runner import evaluate_catalog_quality
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
import publish
import read


def _duck_sql(name: str) -> str:
    sql = answers.expand((answers.ROOT / "answers" / "tables" / f"{name}.sql").read_text())
    sql = re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", sql)
    sql = re.sub(r"\bcolumn([1-9]\d*)\b", lambda m: f"col{int(m.group(1)) - 1}", sql)
    return (
        sql.replace("LEFT ANTI JOIN", "ANTI JOIN")
        .replace("* EXCEPT", "* EXCLUDE")
        .replace(" EXCEPT (", " EXCLUDE (")
        .replace("array_has_any(", "list_has_any(")
        .replace("array_has(", "list_contains(")
        .replace("cardinality(", "len(")
        .replace("first_value(", "first(")
        .replace("make_array(", "list_value(")
    )


def _add_functions(con: duckdb.DuckDBPyConnection, *names: str) -> None:
    for name in names:
        function = json.loads((answers.ROOT / "functions" / name / "function.json").read_text())
        given = ", ".join(argument["name"] for argument in function["arguments"])
        con.execute(f"CREATE MACRO {name}({given}) AS {function['expression']}")


def _make_silver_fixtures(folder: Path, n_rows: int = 104) -> None:
    """Write synthetic Silver mirror Parquets covering all live enum values and edge cases."""
    ext = folder / "external"
    ext.mkdir(parents=True, exist_ok=True)

    # Both CVR summaries use the same places, elections and trust lanes.
    forensics_rows = []
    grades = [
        "reconciled_strict_1pct",
        "reconciled_within_5pct",
        "undercount_partial_masked",
        "partial_cvr",
        "overcount_quarantined",
        "unbenchmarked",
    ]
    grains = ["county", "city", "multi_county_city", "state"]
    lanes = [
        ("official", "official_or_primary"),
        ("civic_reference", "civic_or_academic_reference"),
        ("third_party_mirror", "unverified_third_party_mirror"),
    ]
    modes = ["separable_explicit", "combined_residual_only", "candidate_selections_only"]
    states = [
        "AK",
        "DE",
        "VT",
        "WY",
        "ND",
        "SD",
        "MT",
        "MD",
        "OH",
        "FL",
        "CA",
        "TX",
        "WI",
        "MN",
        "CO",
        "KS",
        "NC",
        "VA",
        "GA",
        "PA",
        "MI",
        "NV",
        "AZ",
        "WA",
        "OR",
        "NY",
        "NJ",
        "IL",
        "MA",
        "ME",
    ]
    # One method group per forensics key, including a true zero, a hidden total,
    # a hidden singleton, a small denominator, and two hidden methods with a safe total.
    method_rows = []
    methods = ["in_person_ed", "early_in_person", "mail_absentee", "provisional", "other_or_all"]
    examples = {
        0: (1000, [0, 1000]),
        1: (None, [None, None]),
        2: (None, [None]),
        3: (80, [80]),
        4: (320, [None, None]),
        5: (0, [0]),
    }
    for i in range(n_rows):
        total, counts = examples.get(i, (1000, [1000]))
        grain = grains[i % len(grains)]
        lane, trust = lanes[i % len(lanes)]
        mode = modes[i % len(modes)]
        grade = grades[i % len(grades)] if total is not None else None
        st = "AK" if (grain == "state" and i == 3) else states[i % len(states)]
        yr = 2004 + 2 * (i // len(states))
        fips = f"24{i + 1:03d}" if grain == "county" else None
        geo_code = (
            fips if fips else (f"STATE:{st}" if grain == "state" else f"{grain.upper()}:{i:03d}")
        )
        key = {
            "Year": yr,
            "State_Abbr": "MD" if grain == "county" else st,
            "geo_code": geo_code,
            "election_type": "general",
            "trust_lane": lane,
            "county_fips_2022": fips,
        }
        report_residuals = total not in (0, None) and mode != "candidate_selections_only"
        separate = report_residuals and mode == "separable_explicit"
        forensics_rows.append(
            {
                **key,
                "geo_grain": grain,
                "canonical_geo_label": f"Place {i}",
                "election_label": "" if i % 5 == 0 else "General Election",
                "source_trust": trust,
                "reconciled_vs_official": grade
                in ("reconciled_strict_1pct", "reconciled_within_5pct"),
                "canonical_source_group": f"src_{i % 3}",
                "residual_reporting_mode": mode,
                "cvr_contest_scope": "all",
                "partial_cvr_coverage": grade == "partial_cvr",
                "partial_reason": "subset" if grade == "partial_cvr" else "",
                "top_contest_name": "President",
                "top_contest_ballots_evaluated": float(total) if total is not None else None,
                "top_contest_residual_votes": 15.0 if report_residuals else None,
                "top_contest_residual_vote_rate": 15 / total if report_residuals else None,
                "all_contests_ballot_evaluations": 5.0 * total if total is not None else None,
                "all_contests_undervotes": 60.0 if separate else None,
                "all_contests_overvotes": 5.0 if separate else None,
                "all_contests_residual_votes": 65.0 if report_residuals else None,
                "all_contests_residual_vote_rate": 65 / (5 * total) if report_residuals else None,
                "writein_votes": 0.0 if total is not None else None,
                "n_contests": 5,
                "official_benchmark_votes": 1000.0 if total is not None else None,
                "benchmark_eavs_turnout_tot": 1005.0 if total is not None else None,
                "reconciliation_grade": grade,
                "cvr_vs_official_ratio": total / 1000 if total is not None else None,
                "source_r2_key_count": 1,
            }
        )
        for j, count in enumerate(counts):
            method_rows.append(
                {
                    **key,
                    "voting_method_group": methods[(i + j) % len(methods)],
                    "ballots_cast": count,
                    "county_total_ballots": total,
                    "ballot_share": count / total if count is not None and total >= 100 else None,
                    "is_suppressed": count is None,
                    "suppression_reason": "k11_suppressed"
                    if count is None
                    else ("rate_total_lt_100" if total < 100 else ""),
                }
            )
    pq.write_table(
        pa.Table.from_pylist(forensics_rows), ext / "silver_cvr_county_forensics_rollup.parquet"
    )
    pq.write_table(
        pa.Table.from_pylist(method_rows), ext / "silver_cvr_ballot_method_rollup.parquet"
    )

    # 3. silver_enr_ballot_mode_rollup: includes NULL/blank election_date coalesced to 'unknown'.
    enr_rows = []
    cats = ["candidate", "ballot_measure", "ranked_choice"]
    vtypes = [
        "in_person_ed",
        "early_in_person",
        "mail_absentee",
        "provisional",
        "other_mode",
        "all_modes_unsplit",
    ]
    for i in range(n_rows):
        enr_rows.append(
            {
                "Year": 2026 if i % 4 == 0 else 2024,
                "State_Abbr": "AK" if i == 0 else "OH",
                "geo_code": "STATE:AK" if i == 0 else f"39{i + 1:03d}",
                "election_date": None if i == 0 else ("unknown" if i == 1 else "2024-11-05"),
                "election_type": "general",
                "contest_category": cats[i % len(cats)],
                "vote_type_canonical": vtypes[i % len(vtypes)],
                "source_trust": lanes[i % len(lanes)][1],
                "county_fips_2022": None if i == 0 else f"39{i + 1:03d}",
                "geo_grain": "state" if i == 0 else "county",
                "canonical_geo_label": "Alaska" if i == 0 else f"County {i}",
                "total_votes": 1200 + i,
                "n_contests": 3,
                "precincts_participating": 20,
                "precincts_reported": 20,
                "all_precincts_reported": i % 2 == 0,
                "source_r2_key_count": 1,
            }
        )
    pq.write_table(pa.Table.from_pylist(enr_rows), ext / "silver_enr_ballot_mode_rollup.parquet")

    # 4. silver_coverage_rollup: city/county/state rows + PDF count conservation.
    cov_rows = []
    for county in forensics_rows:
        official = county["trust_lane"] == "official"
        cov_rows.append(
            {
                "Year": county["Year"],
                "State_Abbr": county["State_Abbr"],
                "geo_code": county["geo_code"],
                "election_type": county["election_type"],
                "county_fips_2022": county["county_fips_2022"],
                "geo_grain": county["geo_grain"],
                "canonical_geo_label": county["canonical_geo_label"],
                "has_official_cvr": official,
                "has_mirror_cvr": not official,
                "cvr_residual_reporting_mode": county["residual_reporting_mode"],
                "cvr_reconciliation_grade": county["reconciliation_grade"],
                "has_enr": True,
                "enr_all_precincts_reported": True,
                "enr_has_ballot_modes": True,
                "official_pdf_doc_count": 5,
                "official_audit_pdf_count": 2,
                "official_canvass_pdf_count": 3,
            }
        )
    pq.write_table(pa.Table.from_pylist(cov_rows), ext / "silver_coverage_rollup.parquet")


def test_wave_g2a_source_contracts_plan_and_read_offline(tmp_path: Path) -> None:
    """All 4 Silver source contracts pass read.py privacy/coercion gates and DDK planning."""
    _make_silver_fixtures(tmp_path, n_rows=8)
    planned = {
        table.name: table for table in plan_tables(load_project(answers.ROOT / "project.ddk.json"))
    }
    for name in (
        "silver_cvr_county_forensics_rollup",
        "silver_cvr_ballot_method_rollup",
        "silver_enr_ballot_mode_rollup",
        "silver_coverage_rollup",
    ):
        assert name in planned
        raw_path = tmp_path / "external" / f"{name}.parquet"
        table = read.raw_table(str(raw_path), {"format": "parquet"}, raw_path.read_bytes())
        assert table.num_rows == (11 if name == "silver_cvr_ballot_method_rollup" else 8)
        assert "year" in table.column_names and "state_abbr" in table.column_names
        contract = json.loads((answers.ROOT / "sources" / f"{name}.json").read_text())
        read.refuse_absent(contract, [(contract["servers"][0], table.column_names)])
        if name == "silver_cvr_ballot_method_rollup":
            assert table["suppression_reason"].null_count > 0


def test_cvr_missing_grade_keeps_mask_and_rejects_top_residual_disclosure() -> None:
    con = duckdb.connect()
    source = "silver_cvr_county_forensics_rollup"
    con.execute(f"CREATE TABLE {source} AS {answers.source_sql(source, [])}")
    con.execute(f"""
        INSERT INTO {source} (residual_reporting_mode, reconciliation_grade,
            all_contests_ballot_evaluations, all_contests_overvotes, all_contests_undervotes,
            all_contests_residual_votes, all_contests_residual_vote_rate,
            top_contest_residual_votes, top_contest_residual_vote_rate)
        VALUES ('separable_explicit', NULL, 1000, NULL, NULL, 5, 0.005, 3, 0.003)
    """)
    name = "cvr_county_forensics_summary"
    con.execute(f"CREATE TABLE masked AS {_duck_sql(name)}")
    assert con.sql("""
        SELECT is_suppressed, all_contests_residual_votes, all_contests_residual_vote_rate,
               top_contest_residual_votes, top_contest_residual_vote_rate FROM masked
    """).fetchall() == [(True, None, None, None, None)]
    quality = json.loads((answers.ROOT / "answers/contracts" / f"{name}.json").read_text())[
        "schema"
    ][0]["quality"]
    rule = next(r["query"] for r in quality if r["id"] == "overvotes_k11").replace(
        "${object}", "masked"
    )
    for votes, rate, violations in [
        (None, None, 0),
        (5, None, 1),
        (None, 0.005, 1),
        (0, 0, 0),
        (10.5, 0.0105, 1),
        (11, 0.011, 1),
        (12, 0.012, 1),
        (12.5, 0.0125, 0),
        (13, 0.013, 0),
    ]:
        con.execute(
            "UPDATE masked SET top_contest_residual_votes=?, top_contest_residual_vote_rate=?",
            [votes, rate],
        )
        assert con.execute(rule).fetchone() == (violations,)


def test_cvr_privacy_columns_agree_across_source_and_answer_contracts() -> None:
    for source, answer, nullable in [
        (
            "silver_cvr_ballot_method_rollup",
            "cvr_county_ballot_method_summary",
            ["county_total_ballots"],
        ),
        (
            "silver_cvr_county_forensics_rollup",
            "cvr_county_forensics_summary",
            [
                "top_contest_ballots_evaluated",
                "all_contests_ballot_evaluations",
                "reconciliation_grade",
            ],
        ),
        ("silver_coverage_rollup", "silver_election_data_coverage", ["cvr_reconciliation_grade"]),
    ]:
        for path in (answers.ROOT / "sources" / f"{source}.json", answers.CONTRACTS[answer]):
            schema = json.loads(path.read_text())["schema"][0]
            props = {p["name"]: p for p in schema["properties"]}
            for name in nullable:
                assert not props[name].get("required", False), (path, name)
            if "suppression_reason" in props:
                assert props["county_total_ballots"]["logicalTypeOptions"]["minimum"] == 0
                rules = {r["id"]: r for r in props["suppression_reason"]["quality"]}
                assert rules["suppression_reason:known"]["arguments"]["validValues"] == [
                    "k11_suppressed",
                    "rate_total_lt_100",
                ]


@pytest.mark.parametrize(
    "name",
    [
        "enr_ballot_mode_county_summary",
        "silver_election_data_coverage",
        "mart_5_tech_audits_certification",
    ],
)
def test_silver_cautions_and_sources_reach_the_catalog(name: str) -> None:
    words = json.loads((answers.ROOT / "wording.json").read_text())
    sources = json.loads((answers.ROOT / "publishers.json").read_text())
    table = publish.described_by(publish.public_contract(name))
    table.update(contract_object=name, catalog_id=name)
    record = {"target": {"datasetId": name}}
    descriptor = {
        "tables": [table],
        "extensions": {"urn:ddk:publisher:discovery": {"records": [record]}},
    }
    publish.add_sources(descriptor, words, sources)
    warnings = "\n".join(c["summary"] for c in record["cautions"])
    assert warnings == table["contract"]["description"]["limitations"]
    assert "_" not in warnings
    if name == "mart_5_tech_audits_certification":
        assert "general election" in warnings and "official audit or canvass PDF" in warnings
        assert "zero or blank" in warnings and "does not mean the state skipped" in warnings
        for key in ("official_enr_and_reports", "state_county_cvrs"):
            source = sources["publishers"][key]
            assert source["name"] in record["citation"]["text"]
            license_terms = sources["licenses"][source["license"]]
            assert (source | {"license": license_terms}) in record["publishers"]
    else:
        assert "election-night" in warnings and "precinct" in warnings
        assert "does not show whether officials certified" in warnings and "canvass" in warnings
        if name == "silver_election_data_coverage":
            assert "civic/academic reference" in warnings and "third-party" in warnings


def test_wave_g2a_gold_tables_build_and_enforce_quality_gates(tmp_path: Path) -> None:
    """Build all 4 Gold tables via DocSpec, preserve STATE:AK/city rows, and verify negative controls."""
    if shutil.which(answers.DOCSPEC) is None:
        pytest.skip("docspec binary not available")

    data_dir, out_dir, work_dir = tmp_path / "data", tmp_path / "out", tmp_path / "work"
    _make_silver_fixtures(data_dir, n_rows=104)
    gold_tables = [
        "cvr_county_forensics_summary",
        "cvr_county_ballot_method_summary",
        "enr_ballot_mode_county_summary",
        "silver_election_data_coverage",
    ]
    spec = answers.job(data_dir, out_dir, work_dir, gold_tables)
    spec_path = work_dir / "g2a_job.json"
    spec_path.write_text(json.dumps(spec))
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

    # Preserve non-county rows (STATE:AK and city) and coalesce missing election_date -> 'unknown'.
    forensics = pq.read_table(out_dir / "cvr_county_forensics_summary.parquet").to_pylist()
    assert len(forensics) == 104
    hidden_splits = [r for r in forensics if r["is_suppressed"]]
    assert hidden_splits
    assert all(
        r["all_contests_overvotes"] is None and r["all_contests_undervotes"] is None
        for r in hidden_splits
    )
    assert any(r["geo_code"] == "STATE:AK" and r["county_fips_2022"] is None for r in forensics)
    assert any(r["geo_grain"] == "city" and r["county_fips_2022"] is None for r in forensics)
    methods = pq.read_table(out_dir / "cvr_county_ballot_method_summary.parquet").to_pylist()
    assert any(r["ballots_cast"] == 0 and r["ballot_share"] == 0 for r in methods)
    [zero] = [r for r in methods if r["county_total_ballots"] == 0]
    assert zero["ballots_cast"] == 0 and zero["ballot_share"] is None
    assert not zero["is_suppressed"] and zero["suppression_reason"] == "rate_total_lt_100"
    hidden = [r for r in methods if r["county_total_ballots"] is None]
    assert len(hidden) == 3
    assert all(r["is_suppressed"] and r["suppression_reason"] == "k11_suppressed" for r in hidden)
    key = ("Year", "State_Abbr", "geo_code", "election_type", "trust_lane")
    by_key = {tuple(r[k] for k in key): r for r in forensics}
    coverage = pq.read_table(out_dir / "silver_election_data_coverage.parquet").to_pylist()
    grades = {tuple(r[k] for k in key[:-1]): r["cvr_reconciliation_grade"] for r in coverage}
    for row in hidden:
        county = by_key[tuple(row[k] for k in key)]
        assert county["n_contests"] == 5
        assert county["top_contest_ballots_evaluated"] is None
        assert county["all_contests_ballot_evaluations"] is None
        assert county["cvr_vs_official_ratio"] is None
        assert county["official_benchmark_votes"] is county["benchmark_eavs_turnout_tot"] is None
        assert county["reconciled_vs_official"] is False
        assert county["reconciliation_grade"] is grades[tuple(row[k] for k in key[:-1])] is None
    assert by_key[tuple(zero[k] for k in key)]["top_contest_ballots_evaluated"] == 0
    enr = pq.read_table(out_dir / "enr_ballot_mode_county_summary.parquet").to_pylist()
    assert len(enr) == 104
    assert all("all_precincts_reported" in r for r in enr)
    assert all("enr_all_precincts_reported" in r for r in coverage)
    assert any(r["source_trust"] == "civic_or_academic_reference" for r in enr)
    assert any(r["geo_code"] == "STATE:AK" and r["election_date"] == "unknown" for r in enr)

    # All 4 contracts must pass 100% of library + SQL quality rules.
    def _eval_quality(parquet_map: dict[str, Path]) -> dict:
        datasets = []
        for table_name in parquet_map:
            schema = json.loads(answers.CONTRACTS[table_name].read_text())["schema"][0]
            datasets.append(
                {**schema, "properties": answers.contract_columns(table_name), "alias": table_name}
            )
        return evaluate_catalog_quality(
            {"datasets": datasets}, parquet_map=parquet_map, include_join_metrics=False
        )

    gold_map = {t: out_dir / f"{t}.parquet" for t in gold_tables}
    report = _eval_quality(gold_map)
    assert report["unmapped_count"] == 0
    assert report["violations"] == []

    # Planted negative controls: violating each SQL quality rule fails closed.
    con = duckdb.connect(config={"threads": 1})
    enr_name = "enr_ballot_mode_county_summary"
    bad_enr_path = tmp_path / "bad_enr.parquet"
    con.execute(
        "COPY (SELECT * REPLACE ('unknown' AS source_trust) FROM read_parquet(?)) TO ?",
        [str(gold_map[enr_name]), str(bad_enr_path)],
    )
    bad_enr = _eval_quality({enr_name: bad_enr_path})
    assert {v["rule_id"] for v in bad_enr["violations"]} == {"source_trust:known"}

    bad_forensics_path = tmp_path / "bad_forensics.parquet"
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{gold_map['cvr_county_forensics_summary'].as_posix()}') "
        "UNION ALL SELECT 2024, 'MD', '99999', 'general', 'official', '99999', 'county', 'Bad', NULL, "
        "'official_or_primary', false, 'x', 'candidate_selections_only', 'all', false, NULL, 'Pres', "
        "100.0, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1, NULL, NULL, 'unbenchmarked', NULL, 1, false) "
        f"TO '{bad_forensics_path.as_posix()}'"
    )
    bad_forensics = _eval_quality({"cvr_county_forensics_summary": bad_forensics_path})
    assert any(v["rule_id"] == "no_fake_zero_residual" for v in bad_forensics["violations"])

    # Planted negative control: candidate_selections_only with NULL counts but 0.0 residual rate.
    bad_rate_path = tmp_path / "bad_forensics_rate.parquet"
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{gold_map['cvr_county_forensics_summary'].as_posix()}') "
        "UNION ALL SELECT 2024, 'MD', '99998', 'general', 'official', '99998', 'county', 'BadRate', NULL, "
        "'official_or_primary', false, 'x', 'candidate_selections_only', 'all', false, NULL, 'Pres', "
        "100.0, NULL, 0.0, 100.0, NULL, NULL, NULL, 0.0, 0.0, 1, NULL, NULL, 'unbenchmarked', NULL, 1, false) "
        f"TO '{bad_rate_path.as_posix()}'"
    )
    bad_rate = _eval_quality({"cvr_county_forensics_summary": bad_rate_path})
    assert any(v["rule_id"] == "no_fake_zero_residual" for v in bad_rate["violations"])

    # A grade alone gives away the total when the official benchmark is public.
    name = "cvr_county_forensics_summary"
    con.execute(
        "COPY (SELECT * REPLACE (coalesce(reconciliation_grade, 'reconciled_strict_1pct') "
        "AS reconciliation_grade) FROM read_parquet(?)) TO ?",
        [str(gold_map[name]), str(bad_forensics_path)],
    )
    violations = _eval_quality({name: bad_forensics_path})["violations"]
    assert {v["rule_id"] for v in violations} == {"privacy_masked_row_clean"}

    bad_method_path = tmp_path / "bad_method.parquet"
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{gold_map['cvr_county_ballot_method_summary'].as_posix()}') "
        "UNION ALL SELECT 2024, 'MD', '99999', 'general', 'official', 'provisional', '99999', 5, 500, 0.01, false, NULL) "
        f"TO '{bad_method_path.as_posix()}'"
    )
    bad_method = _eval_quality({"cvr_county_ballot_method_summary": bad_method_path})
    assert any(v["rule_id"] == "k11_suppressed_masked" for v in bad_method["violations"])

    bad_small_total_path = tmp_path / "bad_method_small_total.parquet"
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{gold_map['cvr_county_ballot_method_summary'].as_posix()}') "
        "UNION ALL SELECT 2024, 'MD', '99998', 'general', 'official', 'mail_absentee', '99998', 20, 80, 0.25, false, NULL) "
        f"TO '{bad_small_total_path.as_posix()}'"
    )
    bad_small_total = _eval_quality({"cvr_county_ballot_method_summary": bad_small_total_path})
    assert any(v["rule_id"] == "k11_suppressed_masked" for v in bad_small_total["violations"])

    method_name = "cvr_county_ballot_method_summary"
    for change, rule in [
        ("NULL AS suppression_reason", "k11_suppressed_masked"),
        ("'k11_suppressed' AS suppression_reason", "k11_suppressed_masked"),
        ("'k11_complement' AS suppression_reason", "suppression_reason:known"),
        ("11 AS county_total_ballots", "k11_stratum_slack"),
    ]:
        con.execute(
            f"COPY (SELECT * REPLACE ({change}) FROM read_parquet(?)) TO ?",
            [str(gold_map[method_name]), str(bad_method_path)],
        )
        violations = _eval_quality({method_name: bad_method_path})["violations"]
        assert rule in {v["rule_id"] for v in violations}, change

    bad_cov_path = tmp_path / "bad_cov.parquet"
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{gold_map['silver_election_data_coverage'].as_posix()}') "
        "UNION ALL SELECT 2024, 'MD', '99999', 'general', '99999', 'county', 'Bad', true, false, "
        "'separable_explicit', 'reconciled_strict_1pct', true, true, true, 2, 2, 2) "
        f"TO '{bad_cov_path.as_posix()}'"
    )
    bad_cov = _eval_quality({"silver_election_data_coverage": bad_cov_path})
    assert any(v["rule_id"] == "pdf_counts_fit" for v in bad_cov["violations"])


def test_mart5_general_archive_counts_preserve_state_years() -> None:
    """Exact repeats, other elections and mirror-only places must not inflate the counts."""
    con = duckdb.connect(config={"threads": 1})
    _add_functions(con, "unless")
    con.execute("""
        CREATE TABLE state_totals AS
        SELECT *, 1 AS jurisdictions, 100 AS turnout_tot, 0 AS paperless_dre,
               0 AS electronic_poll_books, true AS has_state_rates
        FROM (VALUES (2024, 'MN'), (2022, 'MN'), (2024, 'RI'), (2024, 'VT')) s("Year", "State_Abbr");
        CREATE TABLE verified_voting_equipment AS SELECT *, false AS verifier_has_paperless_dre,
            false AS verifier_has_standalone_paperless_dre, false AS verifier_has_hybrid_paperless_dre,
            false AS verifier_all_mail_ballot FROM (VALUES
            (2022, 'MN', NULL),
            (2024, 'MN', 'Hand marked paper ballots and BMDs'),
            (2024, 'MN', 'Ballot Marking Devices for all voters'),
            (2024, 'RI', 'DREs with VVPAT for all voters')
        ) m("Year", "State_Abbr", verifier_ed_marking_method);
        CREATE TABLE verified_voting_audit_laws ("Year" INT, "State_Abbr" VARCHAR,
            has_audit_law BOOLEAN, has_rla BOOLEAN, is_binding BOOLEAN,
            all_ballots_audited BOOLEAN, audit_main_text VARCHAR, audit_main_code VARCHAR, audit_binding_text VARCHAR);
        INSERT INTO verified_voting_audit_laws VALUES (2022, 'MN', true, false, true, true, 'Traditional audit', 'ATRA', 'Binding');
        CREATE TABLE certified_equipment ("Year" INT, systems INT, vvsg_2 INT, notices INT);
        CREATE TABLE test_labs ("Year" INT, "State_Abbr" VARCHAR, total INT, in_state INT);
        CREATE TABLE state_recount_audits ("Year" INT, "State_Abbr" VARCHAR, contests INT, batches INT, variance DOUBLE, source VARCHAR, manifest_abs_variance DOUBLE, tally_abs_variance DOUBLE, margin_abs_variance DOUBLE);
        INSERT INTO state_recount_audits VALUES (2024, 'RI', 1, 1, 2.0, 'ri_rla', NULL, NULL, 2.0);
        CREATE TABLE state_survey_ratios ("Year" INT, "State_Abbr" VARCHAR, in_person_voters_per_pollworker DOUBLE, new_pollworker_share DOUBLE, paperless_dre_voter_share DOUBLE, epb_voter_share DOUBLE, pworker_recruit_difficult_jurisdiction_share DOUBLE, pworker_recruit_difficult_voter_share DOUBLE, pworker_recruit_response_share DOUBLE);
        CREATE TABLE state_survey_counts ("Year" INT, "State_Abbr" VARCHAR, in_person_turnout DOUBLE, pworker_tot DOUBLE, pworker_new DOUBLE);
        CREATE TABLE state_errors ("Year" INT, "State_Abbr" VARCHAR, pollworker_floor BOOLEAN);
        CREATE TABLE silver_election_data_coverage AS SELECT * FROM (VALUES
            (2024, 'MN', '27053', 'general', 2, 1, true, false),
            (2024, 'MN', '27053', 'general', 2, 1, true, false),
            (2024, 'MN', '27003', 'general', 2, 1, true, true),
            (2024, 'MN', 'STATE:MN', 'general', 0, 3, false, true),
            (2024, 'MN', '27053', 'primary', 20, 30, true, false),
            (2022, 'MN', '27053', 'general', 0, 0, false, true),
            -- Conflicting inventories for the same place cannot support a state total.
            (2024, 'RI', 'STATE:RI', 'general', 1, 3, true, false),
            (2024, 'RI', 'STATE:RI', 'general', 2, 3, true, false),
            (2024, 'VT', 'STATE:VT', 'special', 9, 9, true, false),
            (2024, 'DE', 'STATE:DE', 'general', 5, 5, true, false)
        ) t("Year", "State_Abbr", geo_code, election_type, official_audit_pdf_count,
            official_canvass_pdf_count, has_official_cvr, has_mirror_cvr);
    """)
    name = "mart_5_tech_audits_certification"
    con.execute(f"CREATE TABLE mart AS {_duck_sql(name)}")
    assert con.table("mart").columns == [c["name"] for c in answers.contract_columns(name)]
    assert con.execute("""
        SELECT "Year", "State_Abbr", silver_official_audit_pdf_count,
               silver_official_canvass_pdf_count, silver_official_cvr_jurisdiction_count,
               has_silver_official_cvr
        FROM mart ORDER BY 1, 2
    """).fetchall() == [
        (2022, "MN", 0, 0, 0, False),
        (2024, "MN", 4, 5, 2, True),
        (2024, "RI", None, None, None, None),
        (2024, "VT", None, None, None, None),
    ]
    assert con.execute("""
        SELECT "Year", "State_Abbr", vv_hmpb_jurisdiction_count, vv_universal_bmd_jurisdiction_count,
               vv_audit_main_code, state_rla_manifest_abs_variance, state_rla_tally_abs_variance,
               state_rla_margin_abs_variance, vv_audit_binding_text
        FROM mart ORDER BY 1, 2
    """).fetchall() == [
        (2022, "MN", None, None, "ATRA", None, None, None, "Binding"),
        (2024, "MN", 1, 1, None, None, None, None, None),
        (2024, "RI", 0, 0, None, None, None, 2.0, None),
        (2024, "VT", None, None, None, None, None, None, None),
    ]


def test_precinct_reporting_flags_map_directly_and_keep_answer_fallback(
    tmp_path: Path,
) -> None:
    """Source contracts map native flags directly; answers.py still reads legacy names."""
    from ddk.contract_run import write_job

    data_dir, raw_dir, src_out = tmp_path / "data", tmp_path / "raw_text", tmp_path / "src_out"
    _make_silver_fixtures(data_dir, n_rows=4)
    raw_dir.mkdir()
    src_out.mkdir()
    raw_paths: dict[str, list[Path]] = {}
    for name, new_col, old_col in (
        ("silver_enr_ballot_mode_rollup", "all_precincts_reported", "is_certified_complete"),
        ("silver_coverage_rollup", "enr_all_precincts_reported", "enr_is_certified_complete"),
    ):
        pq_path = data_dir / "external" / f"{name}.parquet"
        contract = json.loads((answers.ROOT / "sources" / f"{name}.json").read_text())
        settings = contract["servers"][0]["customProperties"][0]["value"]
        txt = read.raw_table(str(pq_path), settings, pq_path.read_bytes())
        if name == "silver_enr_ballot_mode_rollup":
            assert txt["n_contests_all_methods"].null_count == len(txt)
            assert txt["top_contest_votes"].null_count == len(txt)
        read.refuse_absent(contract, [(contract["servers"][0], txt.column_names)])
        pq.write_table(txt, raw_out := raw_dir / f"{name}_raw.parquet")
        raw_paths[name] = [raw_out]
        tbl = pq.read_table(pq_path)
        pq.write_table(
            tbl.rename_columns([old_col if c == new_col else c for c in tbl.column_names]), pq_path
        )

    inv = load_project(answers.ROOT / "project.ddk.json")
    src_job, _ = write_job(
        inv, [t for t in plan_tables(inv) if t.name in raw_paths], raw_paths, src_out
    )
    sql = {step["name"]: step["sql"] for step in src_job["steps"]}
    assert "is_certified_complete" not in sql["silver_enr_ballot_mode_rollup"]
    assert 'AS "all_precincts_reported"' in sql["silver_enr_ballot_mode_rollup"]
    assert "enr_is_certified_complete" not in sql["silver_coverage_rollup"]
    assert 'AS "enr_all_precincts_reported"' in sql["silver_coverage_rollup"]

    docspec_bin = shutil.which(answers.DOCSPEC) or (
        str(p) if (p := Path.home() / ".cargo" / "bin" / "docspec").is_file() else None
    )
    if docspec_bin is None:
        pytest.skip("docspec binary not available")

    ans_job = answers.job(
        data_dir,
        tmp_path / "ans_out",
        tmp_path / "ans_work",
        ["enr_ballot_mode_county_summary", "silver_election_data_coverage"],
    )
    for spec, job_name, limits, enr_name, cov_name in (
        (
            src_job,
            "src_job.json",
            answers.ROOT / "limits.json",
            "silver_enr_ballot_mode_rollup",
            "silver_coverage_rollup",
        ),
        (
            ans_job,
            "ans_job.json",
            answers.HERE / "limits.json",
            "enr_ballot_mode_county_summary",
            "silver_election_data_coverage",
        ),
    ):
        for out_spec in spec["outputs"]:
            Path(out_spec["path"]).parent.mkdir(parents=True, exist_ok=True)
        (job_path := tmp_path / job_name).write_text(json.dumps(spec), encoding="utf-8")
        res = subprocess.run(
            [docspec_bin, "--limits", str(limits), "job", "--spec", str(job_path)],
            cwd=answers.ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr + res.stdout
        out = {o["name"]: Path(o["path"]) for o in spec["outputs"]}
        enr = pq.read_table(out[enr_name]).to_pylist()
        cov = pq.read_table(out[cov_name]).to_pylist()
        assert {r["geo_code"]: r["all_precincts_reported"] for r in enr} == {
            "STATE:AK": True,
            "39002": False,
            "39003": True,
            "39004": False,
        }
        assert {r["geo_code"]: r["enr_all_precincts_reported"] for r in cov} == {
            "STATE:AK": True,
            "CITY:001": True,
            "MULTI_COUNTY_CITY:002": True,
            "24001": True,
        }


def test_voting_methods_state_excludes_lever_and_unrecorded_from_some_without_paper() -> None:
    """Only rows whose usual method leaves paper can count in offices_some_without_paper."""
    con = duckdb.connect(config={"threads": 1})
    con.execute("""
        CREATE TABLE verified_voting_equipment AS SELECT * FROM (VALUES
            (2008, 'NY', 1000, true,  'Mechanical Lever Machine'),
            (2008, 'NY', 2000, true,  'DREs without VVPAT for all voters'),
            (2008, 'NY', 3000, true,  NULL),
            (2008, 'NY', 4000, true,  'Hand marked paper ballots and DREs without VVPAT'),
            (2008, 'NY', 5000, false, 'Hand marked paper ballots and BMDs')
        ) t("Year", "State_Abbr", verifier_registered_voters, verifier_has_paperless_dre, verifier_ed_marking_method);
    """)
    con.execute(f"CREATE TABLE voting_methods_state AS {_duck_sql('voting_methods_state')}")
    rows = {
        r[0]: r[1:]
        for r in con.execute("""
            SELECT voting_method, leaves_paper, offices, offices_some_without_paper, registered_voters
            FROM voting_methods_state
        """).fetchall()
    }
    assert rows == {
        "Lever machine": (False, 1, 0, 1000),
        "Electronic machine without a paper record": (False, 1, 0, 2000),
        "Not recorded": (None, 1, 0, 3000),
        "Paper ballot marked by hand": (True, 2, 1, 9000),
    }
    schema = json.loads(answers.CONTRACTS["voting_methods_state"].read_text())["schema"][0]
    for rule in schema["quality"]:
        if rule["type"] == "sql":
            q = rule["query"].replace("${object}", "voting_methods_state")
            assert con.execute(q).fetchone() == (0,), rule["id"]
