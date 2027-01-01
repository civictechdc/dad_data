"""Compare synthetic election archives in both answer engines and test the published safeguards."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from conftest import source
from ddk.odcs_sql_runner import evaluate_catalog_quality
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_guards import _run_docspec
from test_answer_tables import add_functions

import answers

TABLE = "stage_reconciliation_county"
ARCHIVES = [
    "enr_ballot_mode_county_summary",
    "cvr_county_forensics_summary",
    "cvr_county_ballot_method_summary",
]
KEY = [
    "Year",
    "State_Abbr",
    "geo_code",
    "election_date",
    "election_type",
    "trust_lane",
    "contest_category",
]
TOP = "enr_vs_cvr_top_ratio"
ALL = "enr_vs_cvr_all_contests_ratio"
TURNOUT = "enr_vs_eavs_turnout_ratio"
STATUS = "stage_reconciliation_status"
MASKED = [
    "cvr_n_contests",
    "cvr_top_contest_ballots_evaluated",
    "cvr_all_contests_ballot_evaluations",
    "cvr_county_total_ballots",
    "benchmark_eavs_turnout_tot",
    TOP,
    ALL,
    TURNOUT,
]
NC_NOISE = "nc_gs_163_132_5g_small_precinct_masking"
SOURCES = {
    "official": "official_or_primary",
    "civic_reference": "civic_or_academic_reference",
    "third_party_mirror": "unverified_third_party_mirror",
}


def inputs() -> dict[str, pa.Table]:
    results, records, methods, counties = [], [], [], []

    def add(
        code: str,
        *,
        votes: int = 100,
        contests: int = 1,
        cvr_contests: int = 1,
        lane: str = "official",
        cvr_lane: str | None = None,
        state: str = "AL",
        grain: str = "county",
        election: str = "general",
        category: str = "candidate",
        top: int | None = 100,
        turnout: int = 100,
        date: str = "2024-11-05",
    ) -> None:
        common = {
            "Year": 2024,
            "State_Abbr": state,
            "geo_code": code,
            "election_type": election,
            "county_fips_2022": code if grain == "county" else None,
        }
        place = common | {"geo_grain": grain, "canonical_geo_label": code}
        results.append(
            place
            | {
                "election_date": date,
                "contest_category": category,
                "vote_type_canonical": "all_modes_unsplit",
                "source_trust": SOURCES[lane],
                "total_votes": votes,
                "n_contests": contests,
            }
        )
        matched = cvr_lane or lane
        # Leave other counts populated even for a hidden top contest. The join must mask them.
        records.append(
            place
            | {
                "trust_lane": matched,
                "source_trust": SOURCES[matched],
                "top_contest_ballots_evaluated": top,
                "n_contests": cvr_contests,
                "all_contests_ballot_evaluations": 100 * cvr_contests if top != 0 else 0,
                "benchmark_eavs_turnout_tot": 9999,
            }
        )
        for method in ("mail_absentee", "in_person_ed"):
            methods.append(
                common
                | {
                    "trust_lane": matched,
                    "voting_method_group": method,
                    "county_total_ballots": 100,
                    "ballots_cast": 50,
                }
            )
        if grain == "county":
            counties.append(
                {
                    "Year": 2024,
                    "State_Abbr": state,
                    "county_fips_2022": code,
                    "eavs_turnout_tot": float(turnout),
                }
            )

    add("01001", votes=500, contests=5)
    add("01003", votes=460, contests=5, cvr_contests=5)
    add("01005")
    results.append(
        results[-1] | {"election_date": "2024-12-03", "contest_category": "ballot_measure"}
    )
    add("01007", cvr_lane="third_party_mirror")
    add("01009", top=None)
    add("37001", state="NC", votes=108)
    add("37003", state="NC", votes=460, contests=5, cvr_contests=5)
    add("37005", state="NC", votes=95)
    add("01011", votes=108)
    add("01013", votes=98)
    add("01015", votes=95, lane="civic_reference")
    add("01017", votes=105, lane="third_party_mirror")
    add("01019", votes=100, turnout=120)
    add("01021", category="ranked_choice")
    add("01033", turnout=120)
    add("04001", state="AZ", turnout=120, cvr_lane="third_party_mirror")
    add("STATE:AZ", state="AZ", grain="state")
    add("01035")
    results.append(results[-1] | {"contest_category": "ballot_measure", "total_votes": 140})
    add("01023", election="primary")
    add("01025", top=0, turnout=0)
    add("01027", date="unknown")
    add("01029", votes=60)
    results[-1]["vote_type_canonical"] = "in_person_ed"
    results.append(results[-1] | {"vote_type_canonical": "mail_absentee", "total_votes": 40})
    # Same contest in both methods, distinct contests with matching method
    # counts, and a corrupt rollup disagreeing about the number across methods.
    for code, scope, votes in (("01037", 1, 100), ("01039", 2, 60), ("01041", 1, 100)):
        add(code, votes=60)
        results[-1].update(
            vote_type_canonical="in_person_ed",
            n_contests_all_methods=scope,
            top_contest_votes=votes,
        )
        results.append(
            results[-1]
            | {
                "vote_type_canonical": "mail_absentee",
                "total_votes": 40,
                "n_contests_all_methods": 2 if code == "01041" else scope,
            }
        )
    add("STATE:AL", grain="state", votes=1000, top=1000, cvr_contests=2)
    add("CITY:AL", grain="city")
    add("01031", votes=92)
    # A second source has its own date and counts for the same place and election type.
    results.append(
        results[-1]
        | {
            "source_trust": SOURCES["civic_reference"],
            "election_date": "2024-12-03",
            "total_votes": 100,
        }
    )
    records.append(
        records[-1]
        | {
            "trust_lane": "civic_reference",
            "source_trust": SOURCES["civic_reference"],
            "top_contest_ballots_evaluated": 200,
        }
    )
    return {
        "silver_enr_ballot_mode_rollup": source("silver_enr_ballot_mode_rollup", results),
        "silver_cvr_county_forensics_rollup": source("silver_cvr_county_forensics_rollup", records),
        "silver_cvr_ballot_method_rollup": source("silver_cvr_ballot_method_rollup", methods),
        "county_totals": pa.Table.from_pylist(counties),
        "state_totals": pa.table(
            {"Year": [2024, 2024], "State_Abbr": ["AL", "AZ"], "turnout_tot": [1000.0, 120.0]}
        ),
        "county_errors": pa.table(
            {
                "Year": [2024],
                "State_Abbr": ["AL"],
                "county_fips_2022": ["01033"],
                "turnout_error": [True],
            }
        ),
        "state_errors": pa.table(
            {"Year": [2024, 2022], "State_Abbr": ["AZ", "AL"], "turnout_error": [True, True]}
        ),
    }


@pytest.fixture(scope="module", params=["docspec", "duckdb"])
def rows(request, tmp_path_factory: pytest.TempPathFactory) -> list[dict]:
    columns = answers.contract_columns(TABLE)
    assert [(c["name"], c["primaryKeyPosition"]) for c in columns if c.get("primaryKey")] == list(
        zip(KEY, range(1, 8), strict=True)
    )
    given = inputs()
    steps = [answers.table_step(name)[0] for name in [*ARCHIVES, TABLE]]
    work = tmp_path_factory.mktemp("reconciliation")
    if request.param == "docspec":
        if shutil.which(answers.DOCSPEC) is None:
            pytest.skip("docspec binary not available")
        outputs = [(TABLE, [c["name"] for c in columns], KEY)]
        found = _run_docspec(work, given, steps, outputs)[TABLE]
    else:
        with answers.open_check_duckdb(answers.HERE / "limits.json", spill_parent=work) as con:
            add_functions(con, "share")
            for name, table in given.items():
                con.register(name, table)
            for step in steps:
                con.execute(f"CREATE TABLE {step['name']} AS {step['sql']}")
            found = con.table(TABLE).to_arrow_table().to_pylist()
    keys = {tuple(row[k] for k in KEY) for row in found}
    assert len(keys) == len(found) == given["silver_enr_ballot_mode_rollup"].num_rows - 4
    return found


def test_distinct_contests_across_methods(rows: list[dict]) -> None:
    places = {r["geo_code"]: r for r in rows}
    for code, methods in (("01013", 1), ("01037", 2)):
        row = places[code]
        assert row["enr_vote_method_count"] == methods
        assert row["enr_n_contests"] == 1
        assert row[TOP] == row[TURNOUT] == row[ALL] == row["enr_total_votes"] / 100
    different = places["01039"]
    assert different["enr_n_contests"] == 2 and different["enr_total_votes"] == 100
    assert different[TOP] == different[TURNOUT] == 0.6 and different[ALL] is None
    for code in ("01029", "01041"):
        unknown = places[code]
        assert unknown["enr_n_contests"] is unknown[TOP] is unknown[TURNOUT] is None


def test_only_comparable_counts_get_ratios(rows: list[dict]) -> None:
    by_place = {r["geo_code"]: r for r in rows if r["trust_lane"] == "official"}
    for code in ("01001", "01003"):
        row = by_place[code]
        assert row["enr_n_contests"] == 5 and not row["enr_is_single_contest"]
        assert row[TOP] is row[TURNOUT] is None
        assert row[STATUS] == "enr_multi_contest_unguarded"
    assert by_place["01001"][ALL] is None
    assert by_place["01003"][ALL] == pytest.approx(0.92)
    dates = [r for r in rows if r["geo_code"] == "01005"]
    assert len(dates) == 2
    for row in dates:
        assert row["enr_election_date_count"] == 2
        assert row[TOP] is row[TURNOUT] is row[ALL] is None
        assert row[STATUS] == "enr_multi_date_ambiguous"
    ranked = by_place["01021"]
    assert ranked[TOP] is ranked[TURNOUT] is ranked[ALL] is None
    assert ranked[STATUS] == "no_comparable_counts"
    assert by_place["01023"][TURNOUT] is by_place["01023"]["benchmark_eavs_turnout_tot"] is None
    for code in ("01025", "01027", "01029"):
        row = by_place[code]
        assert row[TOP] is row[TURNOUT] is row[ALL] is None
        assert row[STATUS] != "matched_within_5pct"
    assert by_place["01025"]["cvr_is_privacy_masked"] is False
    assert by_place["01029"]["enr_total_votes"] == 100
    assert by_place["01029"]["enr_n_contests"] is None
    assert by_place["STATE:AL"][TURNOUT] == 1
    assert by_place["CITY:AL"]["benchmark_eavs_turnout_tot"] is None


def test_turnout_errors_exclude_only_the_affected_benchmarks(rows: list[dict]) -> None:
    places = {r["geo_code"]: r for r in rows}
    for code in ("01033", "04001", "STATE:AZ"):
        assert places[code]["benchmark_eavs_turnout_tot"] is places[code][TURNOUT] is None
    # Valid ballot records still stand. Without them a bad survey count cannot decide a match.
    for code in ("01033", "STATE:AZ"):
        assert places[code][TOP] == places[code][ALL] == 1
        assert places[code][STATUS] == "matched_within_5pct"
    assert places["04001"][STATUS] == "no_comparable_counts"
    assert places["01019"]["benchmark_eavs_turnout_tot"] == 120
    assert places["STATE:AL"]["benchmark_eavs_turnout_tot"] == 1000


def test_one_category_cannot_stand_in_for_a_mixed_election(rows: list[dict]) -> None:
    mixed = {r["contest_category"]: r for r in rows if r["geo_code"] == "01035"}
    assert mixed.keys() == {"candidate", "ballot_measure"}
    for row in mixed.values():
        assert row["enr_n_contests"] == row["cvr_n_contests"] == 1
        assert row[ALL] is None
        assert row["enr_contest_category_count"] == 2
    assert mixed["ballot_measure"][STATUS] == "no_comparable_counts"
    assert mixed["candidate"][TOP] == mixed["candidate"][TURNOUT] == 1
    assert all(r["enr_contest_category_count"] == 1 for r in rows if r["geo_code"] == "01005")


def test_missing_masked_and_separate_sources(rows: list[dict]) -> None:
    for row in rows:
        assert row["source_trust"] == SOURCES[row["trust_lane"]]
    by_place = {(r["geo_code"], r["trust_lane"]): r for r in rows}
    missing = by_place["01007", "official"]
    assert missing["cvr_trust_lane"] is None and not missing["cvr_is_privacy_masked"]
    assert missing[TOP] is missing[ALL] is missing["cvr_county_total_ballots"] is None
    assert missing[TURNOUT] == 1
    masked = by_place["01009", "official"]
    assert masked["cvr_is_privacy_masked"] and masked[STATUS] == "masked_for_privacy"
    assert all(masked[key] is None for key in MASKED)
    assert masked["enr_total_votes"] == 100
    assert by_place["01031", "official"][TOP] == pytest.approx(0.92)
    civic = by_place["01031", "civic_reference"]
    assert civic["enr_election_date_count"] == 1 and civic[TOP] == 0.5
    assert civic["cvr_county_total_ballots"] is None


def test_gaps_and_inclusive_five_percent_boundary(rows: list[dict]) -> None:
    places = {r["geo_code"]: r for r in rows}
    nc, al = places["37001"], places["01011"]
    assert nc[TOP] == al[TOP] == pytest.approx(1.08)
    assert nc["statutory_noise_regime"] == NC_NOISE
    assert nc[STATUS] == "statutory_privacy_noise_present"
    assert places["37003"][STATUS] == nc[STATUS]
    assert places["37003"][ALL] == pytest.approx(0.92)
    assert places["37005"]["statutory_noise_regime"] == NC_NOISE
    assert places["37005"][STATUS] == "matched_within_5pct"
    assert al["statutory_noise_regime"] == "none_known"
    assert al[STATUS] == "overcount_gt_5pct"
    assert places["01019"][STATUS] == "rolloff_or_shortfall_gt_5pct"
    clean = places["01013"]
    assert clean[TOP] == clean[ALL] == clean[TURNOUT] == pytest.approx(0.98)
    assert clean["cvr_county_total_ballots"] == 100
    for code in ("01013", "01015", "01017"):
        assert places[code][STATUS] == "matched_within_5pct"


def test_contract_rejects_each_planted_violation(rows: list[dict], tmp_path: Path) -> None:
    schema = json.loads(answers.CONTRACTS[TABLE].read_text(encoding="utf-8"))["schema"][0]
    columns = answers.contract_columns(TABLE)
    dataset = {**schema, "properties": columns, "alias": TABLE}
    types = pa.schema([(c["name"], pa.type_for_alias(c["physicalType"])) for c in columns])
    file = tmp_path / "stage.parquet"

    def violations(values: list[dict]) -> set[str]:
        pq.write_table(pa.Table.from_pylist(values, schema=types), file)
        report = evaluate_catalog_quality(
            {"datasets": [dataset]}, parquet_map={TABLE: file}, include_join_metrics=False
        )
        assert report["unmapped_count"] == 0
        return {v["rule_id"] for v in report["violations"]}

    assert violations(rows) == set()
    mistakes = {
        "privacy_masked_clean": [("01009", key, 1) for key in MASKED]
        + [("01009", STATUS, "matched_within_5pct")],
        "n_contests_guard_enforced": [
            ("01001", TOP, 1),
            ("01001", TURNOUT, 1),
            ("01001", ALL, 1),
            ("01005", ALL, 1),
            ("01021", TOP, 1),
            ("01021", ALL, 1),
            ("01035", ALL, 1),
            ("01023", TURNOUT, 1),
            ("01013", "enr_n_contests", 2),
            ("01037", "enr_top_contest_votes", 99),
            ("01039", "enr_top_contest_votes", None),
            ("01039", TOP, 1),
            ("01039", TURNOUT, 1),
            ("01041", TOP, 1),
        ],
        "trust_lane_unpooled": [
            ("01013", "trust_lane", "civic_reference"),
            ("01013", "cvr_trust_lane", "third_party_mirror"),
        ],
        "nc_statutory_noise_labeled": [
            ("37001", STATUS, "overcount_gt_5pct"),
            ("37001", STATUS, "rolloff_or_shortfall_gt_5pct"),
            ("37001", "statutory_noise_regime", "none_known"),
            ("01011", STATUS, "statutory_privacy_noise_present"),
        ],
    }
    assert mistakes.keys() == {r["id"] for r in schema["quality"] if r["type"] == "sql"}
    for rule, changes in mistakes.items():
        for code, field, value in changes:
            row = next(r for r in rows if r["geo_code"] == code)
            assert rule in violations([row | {field: value}]), (rule, code, field)
