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
        "100.0, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1, NULL, NULL, 'unbenchmarked', NULL, 1) "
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
        "100.0, NULL, 0.0, 100.0, NULL, NULL, NULL, 0.0, 0.0, 1, NULL, NULL, 'unbenchmarked', NULL, 1) "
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


def _build_mart8_cvr_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"threads": 1})
    con.execute("CREATE MACRO regexp_like(a, b) AS regexp_matches(a, b)")
    _add_functions(con, "unless", "steady", "code", "share")
    con.execute("""
        CREATE TABLE dim_state (state_fips VARCHAR, "State_Abbr" VARCHAR);
        INSERT INTO dim_state VALUES
            ('02', 'AK'), ('12', 'FL'), ('24', 'MD'), ('48', 'TX');

        CREATE TABLE county_codes (version BIGINT, "State_Abbr" VARCHAR, code VARCHAR, county_name VARCHAR);
        INSERT INTO county_codes VALUES
            (2022, 'TX', '48201', 'Harris County'),
            (2022, 'TX', '48337', 'Montague County'),
            (2022, 'MD', '24001', 'Allegany County'),
            (2022, 'FL', '12005', 'Bay County');

        CREATE TABLE ballots_by_contest ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, exhausted DOUBLE);
        -- Legacy statewide Alaska record in 2020 blocks Silver AK 2020 county rows.
        INSERT INTO ballots_by_contest VALUES (2020, 'AK', NULL, 300000.0, 2000.0, 500.0, NULL);

        CREATE TABLE nv_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);
        CREATE TABLE nyc_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, residual DOUBLE);
        CREATE TABLE ga_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, residual DOUBLE);
        CREATE TABLE dane_wi_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);

        CREATE TABLE kuriwaki_ballots ("Year" BIGINT, "State_Abbr" VARCHAR, county VARCHAR, county_name VARCHAR, ballots DOUBLE, under DOUBLE, over DOUBLE, residual DOUBLE);
        -- Legacy county record for Harris County TX (48201) in 2020 blocks Silver 48201 2020.
        INSERT INTO kuriwaki_ballots VALUES (2020, 'TX', '48201', 'Harris County', 100000.0, 1000.0, 100.0, 1100.0);

        CREATE TABLE silver_cvr_county_forensics_rollup (
            "Year" BIGINT, "State_Abbr" VARCHAR, geo_code VARCHAR, election_type VARCHAR, trust_lane VARCHAR,
            county_fips_2022 VARCHAR, geo_grain VARCHAR, source_trust VARCHAR, reconciled_vs_official BOOLEAN,
            canonical_source_group VARCHAR, residual_reporting_mode VARCHAR, cvr_contest_scope VARCHAR,
            partial_cvr_coverage BOOLEAN, all_contests_ballot_evaluations DOUBLE,
            all_contests_undervotes DOUBLE, all_contests_overvotes DOUBLE, all_contests_residual_votes DOUBLE,
            reconciliation_grade VARCHAR
        );
        INSERT INTO silver_cvr_county_forensics_rollup VALUES
            -- ADMITTED 1: Official reconciled separable_explicit general county CVR (MD 24001, 2024).
            (2024, 'MD', '24001', 'general', 'official', '24001', 'county', 'official_or_primary', true, 'tier4_serp_md', 'separable_explicit', 'all', false, 20000.0, 1800.0, 200.0, 2000.0, 'reconciled_strict_1pct'),
            -- ADMITTED 2: Official reconciled combined_residual_only general county CVR (FL 12005, 2022) -> under/over MUST be NULL.
            (2022, 'FL', '12005', 'general', 'official', '12005', 'county', 'official_or_primary', true, 'tier22b_fl', 'combined_residual_only', 'all_contests', false, 15000.0, 0.0, 0.0, 900.0, 'reconciled_within_5pct'),
            -- ADMITTED 2b: Genuine zero-overvote separable_explicit Silver county (FL 12063, 2022) sharing FL-02 with combined_residual_only 12005.
            (2022, 'FL', '12063', 'general', 'official', '12063', 'county', 'official_or_primary', true, 'tier22b_fl', 'separable_explicit', 'all', false, 5000.0, 300.0, 0.0, 300.0, 'reconciled_strict_1pct'),
            -- ADMITTED 3: Official reconciled 2020 TX Montague (48337) in same district as Kuriwaki Harris (48201) -> mixed scope!
            (2020, 'TX', '48337', 'general', 'official', '48337', 'county', 'official_or_primary', true, 'tier27_tx', 'separable_explicit', 'all', false, 10000.0, 450.0, 50.0, 500.0, 'reconciled_strict_1pct'),
            -- ADMITTED 4: Official reconciled 2026 MD 24001 with top_federal_only scope -> maps to CD120.
            (2026, 'MD', '24001', 'general', 'official', '24001', 'county', 'official_or_primary', true, 'tier4_serp_md', 'separable_explicit', 'top_federal_only', false, 12000.0, 500.0, 100.0, 600.0, 'reconciled_strict_1pct'),
            -- REJECTED (anti-join county): 2020 TX 48201 already in kuriwaki_ballots.
            (2020, 'TX', '48201', 'general', 'official', '48201', 'county', 'official_or_primary', true, 'dup_tx', 'separable_explicit', 'all', false, 99999.0, 900.0, 99.0, 999.0, 'reconciled_strict_1pct'),
            -- REJECTED (anti-join state): 2020 AK county blocked by statewide ak_cvr.
            (2020, 'AK', '02020', 'general', 'official', '02020', 'county', 'official_or_primary', true, 'dup_ak', 'separable_explicit', 'all', false, 50000.0, 400.0, 100.0, 500.0, 'reconciled_strict_1pct'),
            -- REJECTED: third_party_mirror.
            (2024, 'MD', '24003', 'general', 'third_party_mirror', '24003', 'county', 'unverified_third_party_mirror', true, 'mirror', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: partial_cvr_coverage = true.
            (2024, 'MD', '24005', 'general', 'official', '24005', 'county', 'official_or_primary', true, 'part', 'separable_explicit', 'all', true, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: reconciliation_grade = overcount_quarantined.
            (2024, 'MD', '24009', 'general', 'official', '24009', 'county', 'official_or_primary', true, 'over', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'overcount_quarantined'),
            -- REJECTED: residual_reporting_mode = candidate_selections_only.
            (2024, 'MD', '24011', 'general', 'official', '24011', 'county', 'official_or_primary', true, 'cand', 'candidate_selections_only', 'all', false, 10000.0, NULL, NULL, 0.0, 'reconciled_strict_1pct'),
            -- REJECTED: odd year (2023).
            (2023, 'MD', '24013', 'general', 'official', '24013', 'county', 'official_or_primary', true, 'odd', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: non-general election (primary).
            (2024, 'MD', '24015', 'primary', 'official', '24015', 'county', 'official_or_primary', true, 'prim', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: non-county geo_grain ('city').
            (2024, 'MD', 'CITY:1', 'general', 'official', '24017', 'city', 'official_or_primary', true, 'city', 'separable_explicit', 'all', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct'),
            -- REJECTED: scope = 'recount'.
            (2024, 'MD', '24019', 'general', 'official', '24019', 'county', 'official_or_primary', true, 'rec', 'separable_explicit', 'recount', false, 10000.0, 100.0, 10.0, 110.0, 'reconciled_strict_1pct');

        CREATE TABLE county_districts (
            congress BIGINT, cd_geoid VARCHAR, "State_Abbr" VARCHAR, county VARCHAR,
            weight_basis VARCHAR, weight DOUBLE, is_split BOOLEAN, share DOUBLE, is_whole_state BOOLEAN
        );
        INSERT INTO county_districts VALUES
            (118, '0200', 'AK', '02020', 'statewide_at_large', 1.0, false, 1.0, true),
            (118, '1202', 'FL', '12005', 'block_vap_2020', 60.0, false, 1.0, false),
            (118, '1202', 'FL', '12063', 'block_vap_2020', 40.0, false, 1.0, false),
            (119, '1202', 'FL', '12005', 'block_vap_2020', 100.0, false, 1.0, false),
            (120, '1202', 'FL', '12005', 'block_vap_2020', 100.0, false, 1.0, false),
            (118, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (119, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (120, '2406', 'MD', '24001', 'block_vap_2020', 100.0, false, 1.0, false),
            (118, '4813', 'TX', '48201', 'block_vap_2020', 60.0, false, 1.0, false),
            (118, '4813', 'TX', '48337', 'block_vap_2020', 40.0, false, 1.0, false);

        CREATE TABLE district_rates (cd_geoid VARCHAR);
    """)
    return con


def test_wave_g2b_selective_admission_antijoin_scope_and_congress_guard() -> None:
    """Verify ballot_records.sql + district_ballot_records.sql admission, dedup, scope, and CD120 guard."""
    con = _build_mart8_cvr_db()
    con.execute(f"CREATE TABLE ballot_records AS {_duck_sql('ballot_records')}")
    br = {
        (r[1], r[2], r[3]): {
            "ballots": r[4],
            "under": r[5],
            "over": r[6],
            "residual": r[7],
            "sources": r[10],
            "scopes": r[11],
        }
        for r in con.execute("SELECT * FROM ballot_records").fetchall()
    }
    # Exactly 7 place-years: legacy AK 2020, legacy TX 48201 2020, + 5 admitted Silver county-years.
    assert set(br) == {
        (2020, "AK", "AK"),
        (2020, "TX", "48201"),
        (2020, "TX", "48337"),
        (2022, "FL", "12005"),
        (2022, "FL", "12063"),
        (2024, "MD", "24001"),
        (2026, "MD", "24001"),
    }
    # Anti-join kept legacy Kuriwaki 48201 untouched and blocked AK 02020.
    assert br[(2020, "TX", "48201")]["sources"] == ["kuriwaki_2020"]
    assert br[(2020, "TX", "48201")]["ballots"] == 100000.0
    assert br[(2020, "TX", "48201")]["scopes"] == ["top_federal_only"]
    # separable_explicit preserves under/over (including genuine over=0); combined_residual_only masks under/over to NULL.
    assert br[(2024, "MD", "24001")]["under"] == 1800.0
    assert br[(2024, "MD", "24001")]["over"] == 200.0
    assert br[(2024, "MD", "24001")]["sources"] == ["silver_official_tier4_serp_md"]
    assert br[(2022, "FL", "12063")]["under"] == 300.0
    assert br[(2022, "FL", "12063")]["over"] == 0.0
    assert br[(2022, "FL", "12063")]["residual"] == 300.0
    assert br[(2022, "FL", "12005")]["under"] is None
    assert br[(2022, "FL", "12005")]["over"] is None
    assert br[(2022, "FL", "12005")]["residual"] == 900.0

    con.execute(f"CREATE TABLE district_ballot_records AS {_duck_sql('district_ballot_records')}")
    dbr = {
        (r[0], r[2]): {
            "congress": r[1],
            "under": r[15],
            "over": r[16],
            "residual": r[17],
            "sources": r[22],
            "scope": r[23],
        }
        for r in con.execute("SELECT * FROM district_ballot_records").fetchall()
    }
    # Active-cycle Congress routing: 2022 -> 118 (not 119/120), 2024 -> 119 (not 120), 2026 -> 120.
    assert dbr[(2022, "1202")]["congress"] == 118
    assert dbr[(2024, "2406")]["congress"] == 119
    assert dbr[(2026, "2406")]["congress"] == 120
    assert all(row["congress"] < 120 for (year, _), row in dbr.items() if year < 2026)

    # Generalized cvr_contest_scope: all_contests, mixed (kuriwaki + silver), and Silver top_federal_only.
    assert dbr[(2024, "2406")]["scope"] == "all_contests"
    assert dbr[(2020, "4813")]["scope"] == "mixed"
    assert dbr[(2026, "2406")]["scope"] == "top_federal_only"
    # District combining separable_explicit (12063) + combined_residual_only (12005) masks under/over to NULL while summing residual.
    assert dbr[(2022, "1202")]["under"] is None
    assert dbr[(2022, "1202")]["over"] is None
    assert dbr[(2022, "1202")]["residual"] == 1200.0


def test_ranked_only_county_does_not_widen_general_contest_scope() -> None:
    con = _build_mart8_cvr_db()
    con.execute(f"CREATE TABLE ballot_records AS {_duck_sql('ballot_records')}")
    # Harris has federal contests. Give Montague ranked ballots only, with a different scope.
    con.execute("""
        UPDATE ballot_records SET ballots = NULL, under = NULL, over = NULL, residual = NULL,
            ranked_ballots = 1000, exhausted = 25 WHERE place = '48337'
    """)
    assert con.execute(f"""
        SELECT cvr_contest_scope, cvr_ballot_contest_evaluations, cvr_rcv_ballots_cast,
               cvr_rcv_exhausted_ballots, cvr_observed_vap_share
        FROM ({_duck_sql("district_ballot_records")}) WHERE cd_geoid = '4813'
    """).fetchall() == [("top_federal_only", 100000, 1000, 25, 0.6)]


def _build_ballot_tables(con: duckdb.DuckDBPyConnection) -> None:
    for name in ("county_districts", "ballot_records", "district_ballot_records"):
        con.execute(f"CREATE OR REPLACE TABLE {name} AS {_duck_sql(name)}")


def test_overlapping_county_and_direct_cvr_use_one_grain_per_measure() -> None:
    """Hennepin covers 75% of MN-05's adults. Anoka has no records in either year."""
    con = _build_mart8_cvr_db()
    con.execute("""
        INSERT INTO dim_state VALUES ('27', 'MN');
        CREATE TABLE county_district_people AS
        SELECT 'MN' AS "State_Abbr", * FROM
          (VALUES (118), (119)) c(congress) CROSS JOIN (VALUES
            ('27053', '2705', 300000, 0.6), ('27053', '2703', 200000, 0.4),
            ('27003', '2705', 100000, 0.5), ('27003', '2706', 100000, 0.5)
          ) p(county_fips_2022, cd_geoid, adults, share_of_adults);
        INSERT INTO ballots_by_contest VALUES
            (2022, 'MN', NULL, 100000, 1000, 100, 5000),
            (2024, 'MN', NULL, 100000, 1000, 100, 5000);
        INSERT INTO silver_cvr_county_forensics_rollup VALUES
            (2024, 'MN', '27053', 'general', 'official', '27053', 'county', 'official_or_primary',
             true, 'mn_hennepin', 'separable_explicit', 'all', false, 500000, 4000, 1000, 5000,
             'reconciled_strict_1pct');
    """)
    _build_ballot_tables(con)
    direct, overlap = (
        con.sql("""
        SELECT * FROM district_ballot_records WHERE cd_geoid = '2705' ORDER BY "Year"
    """)
        .to_arrow_table()
        .to_pylist()
    )
    assert (direct["Year"], direct["congress"], direct["cd_aggregation_grain"]) == (
        2022,
        118,
        "precinct",
    )
    assert direct["cvr_observed_vap_share"] == 1
    assert direct["cvr_ballot_contest_evaluations"] == 100000
    assert direct["cvr_residual_votes"] == 1100
    assert direct["cvr_sources"] == "minneapolis_rcv_cvr"

    assert (overlap["Year"], overlap["congress"], overlap["cd_aggregation_grain"]) == (
        2024,
        119,
        "county",
    )
    assert overlap["cvr_observed_vap_share"] == 0.75
    assert overlap["exact_share"] == 0
    assert overlap["requires_manski_bounds"] is True
    assert overlap["cvr_ballot_contest_evaluations"] == 300000
    assert overlap["cvr_undervotes"] == 2400
    assert overlap["cvr_overvotes"] == 600
    assert overlap["cvr_residual_votes"] == 3000
    assert overlap["cvr_residual_vote_rate"] == 0.01
    assert overlap["cvr_sources"] == "minneapolis_rcv_cvr;silver_official_mn_hennepin"
    for row in (direct, overlap):
        assert row["cvr_rcv_ballots_cast"] == 100000
        assert row["cvr_rcv_exhausted_ballots"] == 5000
        assert row["cvr_rcv_exhaustion_rate"] == 0.05

    # With no map, the fallback must not add the overlapping district back in.
    con.execute("DELETE FROM county_districts")
    assert con.execute(f"""
        SELECT congress, cd_aggregation_grain, cvr_ballot_contest_evaluations, cvr_rcv_exhausted_ballots
        FROM ({_duck_sql("district_ballot_records")}) WHERE "Year" = 2024 AND cd_geoid = '2700'
    """).fetchall() == [(0, "state_fallback", 500000, 5000)]


def test_official_state_cvrs_route_only_to_at_large_districts() -> None:
    con = _build_mart8_cvr_db()
    con.execute("""
        CREATE TABLE county_district_people AS
        SELECT 119 AS congress, 100.0 AS adults, 1.0 AS share_of_adults, * FROM (VALUES
            ('AK', '02020', '0200'), ('DC', '11001', '1198'), ('DE', '10001', '1000'),
            ('DE', '10003', '1000'), ('ND', '38017', '3800'), ('SD', '46099', '4600'),
            ('VT', '50007', '5000'), ('WY', '56021', '5600'),
            ('RI', '44001', '4401'), ('RI', '44003', '4402')
        ) p("State_Abbr", county_fips_2022, cd_geoid);
        INSERT INTO kuriwaki_ballots VALUES
            (2020, 'DC', NULL, 'Statewide', 800, 5, 1, 6),
            (2020, 'RI', NULL, 'Statewide', 900, 7, 1, 8);
        INSERT INTO silver_cvr_county_forensics_rollup
        SELECT yr, st, 'STATE:' || st, 'general', 'official', NULL, 'state', 'official_or_primary',
               true, 'statewide', CASE WHEN st = 'DE' THEN 'combined_residual_only'
                    ELSE 'separable_explicit' END, 'all', false, 10000, 90, 10, 100, 'reconciled_strict_1pct'
        FROM (
          SELECT DISTINCT 2024 AS yr, "State_Abbr" AS st FROM county_district_people
          UNION ALL
          SELECT 2020, st FROM (VALUES ('AK'), ('DC'), ('RI')) legacy(st)
        ) candidates;
    """)
    _build_ballot_tables(con)
    assert con.execute("""
        SELECT "State_Abbr", place, ballots, sources FROM ballot_records
        WHERE kind = 'state' AND "Year" = 2020 ORDER BY 1
    """).fetchall() == [
        ("AK", "AK", 300000, ["ak_cvr"]),
        ("DC", "DC", 800, ["kuriwaki_2020"]),
        ("RI", "RI", 900, ["kuriwaki_2020"]),
    ]
    assert con.execute("""
        SELECT place, under, over, residual FROM ballot_records
        WHERE kind = 'state' AND "Year" = 2024 AND place IN ('DE', 'VT') ORDER BY 1
    """).fetchall() == [("DE", None, None, 100), ("VT", 90, 10, 100)]
    at_large = ["0200", "1000", "1198", "3800", "4600", "5000", "5600"]
    assert con.execute("""
        SELECT cd_geoid, cd_aggregation_grain, cvr_observed_vap_share,
               cvr_ballot_contest_evaluations, cvr_undervotes, cvr_overvotes, cvr_residual_votes
        FROM district_ballot_records ORDER BY cd_geoid
    """).fetchall() == [
        (
            cd,
            "statewide_at_large",
            1,
            10000,
            None if cd == "1000" else 90,
            None if cd == "1000" else 10,
            100,
        )
        for cd in at_large
    ]


def test_ineligible_state_cvrs_cannot_enter_ballot_records() -> None:
    con = _build_mart8_cvr_db()
    # Vary one guard at a time. A mislabeled lane or source alone must block admission.
    changes = (
        "true AS partial_cvr_coverage",
        "NULL AS partial_cvr_coverage",
        "'candidate_selections_only' AS residual_reporting_mode",
        "false AS reconciled_vs_official",
        "'unbenchmarked' AS reconciliation_grade",
        "'third_party_mirror' AS trust_lane",
        "'civic_reference' AS trust_lane",
        "'civic_or_academic_reference' AS source_trust",
        "'unverified_third_party_mirror' AS source_trust",
        "'primary' AS election_type",
    )
    for change in changes:
        con.execute(f"""
            INSERT INTO silver_cvr_county_forensics_rollup
            SELECT * REPLACE ('VT' AS "State_Abbr", 'STATE:VT' AS geo_code, 'state' AS geo_grain,
                              NULL AS county_fips_2022, {change})
            FROM silver_cvr_county_forensics_rollup WHERE "Year" = 2024 AND geo_code = '24001'
        """)
    assert con.execute("""
        SELECT count(*) FROM silver_cvr_county_forensics_rollup WHERE geo_grain = 'state'
    """).fetchone() == (len(changes),)
    assert con.execute(f"""
        SELECT "Year", place FROM ({_duck_sql("ballot_records")}) WHERE kind = 'state'
    """).fetchall() == [(2020, "AK")]


def test_mart5_general_archive_counts_preserve_state_years() -> None:
    """Exact repeats, other elections and mirror-only places must not inflate the counts."""
    con = duckdb.connect(config={"threads": 1})
    _add_functions(con, "unless")
    con.execute("""
        CREATE TABLE state_totals AS
        SELECT *, 1 AS jurisdictions, 100 AS turnout_tot, 0 AS paperless_dre,
               0 AS electronic_poll_books, true AS has_state_rates
        FROM (VALUES (2024, 'MN'), (2022, 'MN'), (2024, 'RI'), (2024, 'VT')) s("Year", "State_Abbr");
        CREATE TABLE verified_voting_equipment ("Year" INT, "State_Abbr" VARCHAR,
            verifier_has_paperless_dre BOOLEAN, verifier_has_standalone_paperless_dre BOOLEAN,
            verifier_has_hybrid_paperless_dre BOOLEAN, verifier_all_mail_ballot BOOLEAN,
            verifier_ed_marking_method VARCHAR, verifier_ed_tabulation VARCHAR, verifier_has_barcode BOOLEAN,
            verifier_has_day_standard BOOLEAN, verifier_has_early_standard BOOLEAN);
        CREATE TABLE verified_voting_marking AS SELECT * FROM (VALUES
            (2022, 'MN', NULL),
            (2024, 'MN', 'Hand marked paper ballots and BMDs'),
            (2024, 'MN', 'Ballot Marking Devices for all voters'),
            (2024, 'RI', 'DREs with VVPAT for all voters')
        ) m("Year", "State_Abbr", verifier_ed_marking_method);
        CREATE TABLE verified_voting_audit_laws ("Year" INT, "State_Abbr" VARCHAR,
            has_audit_law BOOLEAN, has_rla BOOLEAN, is_binding BOOLEAN,
            all_ballots_audited BOOLEAN, audit_main_text VARCHAR, audit_main_code VARCHAR);
        INSERT INTO verified_voting_audit_laws VALUES (2022, 'MN', true, false, true, true, 'Traditional audit', 'ATRA');
        CREATE TABLE certified_equipment ("Year" INT, systems INT, vvsg_2 INT, notices INT);
        CREATE TABLE test_labs ("Year" INT, "State_Abbr" VARCHAR, total INT, in_state INT);
        CREATE TABLE state_recount_audits ("Year" INT, "State_Abbr" VARCHAR, contests INT,
            batches INT, variance DOUBLE, source VARCHAR, manifest_abs_variance DOUBLE,
            tally_abs_variance DOUBLE, margin_abs_variance DOUBLE);
        INSERT INTO state_recount_audits VALUES (2024, 'RI', 1, 1, 2.0, 'ri_rla', NULL, NULL, 2.0);
        CREATE TABLE state_survey_ratios ("Year" INT, "State_Abbr" VARCHAR,
            in_person_turnout DOUBLE, pworker_tot DOUBLE, pworker_new DOUBLE,
            in_person_voters_per_pollworker DOUBLE, new_pollworker_share DOUBLE,
            paperless_dre_voter_share DOUBLE, epb_voter_share DOUBLE,
            pworker_recruit_difficult_jurisdiction_share DOUBLE,
            pworker_recruit_difficult_voter_share DOUBLE, pworker_recruit_response_share DOUBLE);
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
               state_rla_margin_abs_variance
        FROM mart ORDER BY 1, 2
    """).fetchall() == [
        (2022, "MN", None, None, "ATRA", None, None, None),
        (2024, "MN", 1, 1, None, None, None, None),
        (2024, "RI", 0, 0, None, None, None, 2.0),
        (2024, "VT", None, None, None, None, None, None),
    ]


def test_legacy_certified_complete_parquets_work_in_source_contracts_and_answers(
    tmp_path: Path,
) -> None:
    """Pinned legacy Parquets execute via source contracts & answers.py to new flag names."""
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
        tbl = pq.read_table(pq_path)
        pq.write_table(
            tbl.rename_columns([old_col if c == new_col else c for c in tbl.column_names]), pq_path
        )
        txt = read.raw_table(str(pq_path), {"format": "parquet"}, pq_path.read_bytes())
        contract = json.loads((answers.ROOT / "sources" / f"{name}.json").read_text())
        read.refuse_absent(contract, [(contract["servers"][0], txt.column_names)])
        pq.write_table(txt, raw_out := raw_dir / f"{name}_raw.parquet")
        raw_paths[name] = [raw_out]

    inv = load_project(answers.ROOT / "project.ddk.json")
    src_job, _ = write_job(
        inv, [t for t in plan_tables(inv) if t.name in raw_paths], raw_paths, src_out
    )
    sql = {step["name"]: step["sql"] for step in src_job["steps"]}
    assert "yes(raw.is_certified_complete)" in sql["silver_enr_ballot_mode_rollup"]
    assert 'AS "all_precincts_reported"' in sql["silver_enr_ballot_mode_rollup"]
    assert "yes(raw.enr_is_certified_complete)" in sql["silver_coverage_rollup"]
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
