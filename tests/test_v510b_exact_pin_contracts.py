"""Planted exact-pin (<= 11) negative controls for enough_left_over, CVR contract, and birdie gate."""

from __future__ import annotations

import json
from pathlib import Path
import sys

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_tables import add_functions

ROOT = Path(__file__).resolve().parents[1]
TOOLS_SRC = ROOT / "tools" / "r2_silver_intake"
if str(TOOLS_SRC) not in sys.path:
    sys.path.insert(0, str(TOOLS_SRC))

from r2_silver_intake.k11_birdie_gate import (
    _bucket_sibling_bad,
    _needs_margin_slack,
    _sibling_diff_leaks,
    _three_way_leaks,
    check_birdie_sibling_nc_race,
)


def _parquet_file(tmp_path: Path, name: str, rows: list[dict[str, object]]) -> pq.ParquetFile:
    path = tmp_path / name
    pq.write_table(pa.Table.from_pylist(rows), path)
    return pq.ParquetFile(path)


@pytest.mark.parametrize(
    ("left_over", "hidden_groups", "expected"),
    [
        (0, 0, True),
        (11, 0, True),
        (11, 1, True),
        (11, 2, False),
        (12, 2, False),  # exact-pin: 12 - 1 == 11
        (13, 2, True),  # 13 - 1 == 12 > 11
        (13, 3, False),  # exact-pin: 13 - 2 == 11
        (14, 3, True),  # 14 - 2 == 12 > 11
        (12, None, False),
    ],
)
def test_enough_left_over_exact_pin_boundary(
    left_over: int, hidden_groups: int | None, expected: bool
) -> None:
    with duckdb.connect() as con:
        add_functions(con, "enough_voters", "enough_left_over")
        got = con.execute(
            "SELECT enough_left_over(CAST(? AS DOUBLE), CAST(? AS BIGINT))",
            [left_over, hidden_groups],
        ).fetchone()[0]
    assert got is expected


def test_cvr_contract_k11_stratum_slack_rejects_exact_pin_12() -> None:
    contract = json.loads(
        (ROOT / "answers/contracts/cvr_county_ballot_method_summary.json").read_text()
    )
    query = next(
        rule["query"]
        for rule in contract["schema"][0]["quality"]
        if rule["id"] == "k11_stratum_slack"
    )
    with duckdb.connect() as con:
        for total, expected in ((11, 1), (12, 1), (13, 0)):
            rows = f"""
                SELECT 2024 AS "Year", 'MI' AS "State_Abbr", '26045' AS geo_code,
                       'general' AS election_type, 'official' AS trust_lane,
                       true AS is_suppressed, NULL::BIGINT AS ballots_cast,
                       {total} AS county_total_ballots
                FROM range(2)
            """
            assert con.execute(query.replace("${object}", f"({rows})")).fetchone()[0] == expected


@pytest.mark.parametrize(
    ("residual", "n_hidden", "expected_bad"),
    [
        (11.0, 2, True),
        (12.0, 2, True),  # exact-pin: 12 - 1 == 11
        (13.0, 2, False),
        (13.0, 3, True),  # exact-pin: 13 - 2 == 11
        (14.0, 3, False),
    ],
)
def test_birdie_gate_helpers_reject_exact_pin_slack(
    residual: float, n_hidden: int, expected_bad: bool
) -> None:
    assert _needs_margin_slack(residual, n_hidden, 11) is expected_bad
    assert _sibling_diff_leaks(100.0 + residual, 100.0, n_hidden, 11) is expected_bad
    assert _three_way_leaks(100.0 + residual, 60.0, 40.0, n_hidden, 0, 11) is expected_bad
    assert _three_way_leaks(100.0 + residual, 60.0, 40.0, 0, n_hidden, 11) is expected_bad


@pytest.mark.parametrize(
    ("stage_4_returned", "expected_ok"),
    [
        (112, False),  # vis_b=100, n_hid_b=2 -> rem=12, 12 - 1 == 11 exact-pin -> FAIL
        (113, True),  # vis_b=100, n_hid_b=2 -> rem=13, 13 - 1 == 12 > 11 -> PASS
    ],
)
def test_birdie_gate_end_to_end_exact_pin_against_funnel(
    tmp_path: Path, stage_4_returned: int, expected_ok: bool
) -> None:
    birdie_pf = _parquet_file(
        tmp_path,
        f"birdie_{stage_4_returned}.parquet",
        [
            {
                "year": 2024,
                "state_abbr": "NC",
                "geo_level": "county",
                "geo_id": "37001",
                "outcome_metric": "rej_postal_late_rate",
                "race_group": "white_nh",
                "is_k11_suppressed": False,
                "denominator_n": 100,
                "numerator_n": 20.0,
            },
            {
                "year": 2024,
                "state_abbr": "NC",
                "geo_level": "county",
                "geo_id": "37001",
                "outcome_metric": "rej_postal_late_rate",
                "race_group": "black_nh",
                "is_k11_suppressed": True,
                "denominator_n": None,
                "numerator_n": None,
            },
            {
                "year": 2024,
                "state_abbr": "NC",
                "geo_level": "county",
                "geo_id": "37001",
                "outcome_metric": "rej_postal_late_rate",
                "race_group": "hispanic",
                "is_k11_suppressed": True,
                "denominator_n": None,
                "numerator_n": None,
            },
        ],
    )
    funnel_pf = _parquet_file(
        tmp_path,
        f"funnel_{stage_4_returned}.parquet",
        [
            {
                "year": 2024,
                "state_abbr": "NC",
                "county_fips_2022": "37001",
                "mail_channel": "domestic_mail",
                "stage_4_returned": stage_4_returned,
            }
        ],
    )
    ok, reason, _ = check_birdie_sibling_nc_race(birdie_pf, None, funnel_pf=funnel_pf)
    assert ok is expected_ok
    if not expected_ok:
        assert reason == "birdie_funnel_county_total_disclosure"


@pytest.mark.parametrize(
    ("rem_rej", "expected_bad"),
    [
        (11.0, True),  # slack 10 < 11
        (12.0, True),  # exact-pin: slack 11 == 11
        (13.0, False),  # slack 12 > 11
    ],
)
def test_bucket_sibling_bad_rejects_exact_pin_when_eff_swe_missing(
    rem_rej: float, expected_bad: bool
) -> None:
    metrics = {
        "rej_postal_late_rate": (False, None, 20.0),
        "rej_signature_mismatch_rate": (True, None, None),
        "rej_objective_envelope_rate": (True, None, None),
    }
    sib: dict[str, float | int] = {
        "vis_ret": 0.0,
        "hid_ret": 0,
        "vis_late": 0.0,
        "hid_late": 0,
        "vis_cured": 0.0,
        "hid_cured": 0,
        "vis_swe": 0.0,
        "hid_swe": 0,
        "vis_rej": 20.0 + rem_rej,
        "hid_rej": 0,
        "vis_t2": 0.0,
        "hid_t2": 0,
        "vis_cl": 0.0,
        "hid_cl": 0,
    }
    assert _bucket_sibling_bad(metrics, sib, 11) is expected_bad


@pytest.mark.parametrize(
    ("residual", "expected_violations"),
    [
        (0, 1),
        (10, 1),
        (11, 1),
        (11.5, 1),
        (12, 1),  # exact-pin: over >= 1 => under <= 11
        (13, 0),  # safe: over >= 1 => under <= 12
    ],
)
def test_cvr_forensics_contract_overvotes_k11_rejects_exact_pin_12(
    residual: float, expected_violations: int
) -> None:
    contract = json.loads(
        (ROOT / "answers/contracts/cvr_county_forensics_summary.json").read_text()
    )
    query = next(
        rule["query"] for rule in contract["schema"][0]["quality"] if rule["id"] == "overvotes_k11"
    )
    row = f"""
        SELECT true AS is_suppressed,
               NULL::DOUBLE AS all_contests_overvotes,
               NULL::DOUBLE AS all_contests_undervotes,
               NULL::DOUBLE AS top_contest_residual_votes,
               NULL::DOUBLE AS top_contest_residual_vote_rate,
               CAST({residual} AS DOUBLE) AS all_contests_residual_votes,
               CAST({residual / 100.0} AS DOUBLE) AS all_contests_residual_vote_rate
    """
    with duckdb.connect() as con:
        assert (
            con.execute(query.replace("${object}", f"({row})")).fetchone()[0] == expected_violations
        )


@pytest.mark.parametrize(
    ("residual", "expected_masked"),
    [
        (0.0, True),
        (10.5, True),
        (11.0, True),
        (11.5, True),
        (12.0, True),
        (12.5, False),
        (13.0, False),
    ],
)
def test_cvr_forensics_sql_masks_exact_pin_12_and_keeps_13(
    residual: float, expected_masked: bool
) -> None:
    import answers

    sql = (ROOT / "answers/tables/cvr_county_forensics_summary.sql").read_text(encoding="utf-8")
    source = "silver_cvr_county_forensics_rollup"
    rate = residual / 100.0
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE {source} AS {answers.source_sql(source, [])}")
        con.execute(
            f"""
            INSERT INTO {source} (
                residual_reporting_mode, reconciliation_grade,
                all_contests_ballot_evaluations, all_contests_overvotes, all_contests_undervotes,
                all_contests_residual_votes, all_contests_residual_vote_rate,
                top_contest_residual_votes, top_contest_residual_vote_rate
            )
            VALUES ('separable_explicit', 'reconciled_strict_1pct', 1000, NULL, NULL, ?, ?, ?, ?)
            """,
            [residual, rate, residual, rate],
        )
        got = con.execute(
            f"""
            SELECT is_suppressed,
                   all_contests_residual_votes, all_contests_residual_vote_rate,
                   top_contest_residual_votes, top_contest_residual_vote_rate
            FROM ({sql})
            """
        ).fetchone()
    if residual == 0.0:
        expected = (True, None, None, 0.0, 0.0)
    elif expected_masked:
        expected = (True, None, None, None, None)
    else:
        expected = (True, residual, rate, residual, rate)
    assert got == expected


@pytest.mark.parametrize(
    ("top_residual", "expected_violations"),
    [
        (0.0, 0),
        (10.5, 1),
        (11.0, 1),
        (12.0, 1),
        (12.5, 0),
        (13.0, 0),
    ],
)
def test_cvr_forensics_contract_top_residual_rejects_exact_pin_12(
    top_residual: float, expected_violations: int
) -> None:
    contract = json.loads(
        (ROOT / "answers/contracts/cvr_county_forensics_summary.json").read_text()
    )
    query = next(
        rule["query"] for rule in contract["schema"][0]["quality"] if rule["id"] == "overvotes_k11"
    )
    row = f"""
        SELECT true AS is_suppressed,
               NULL::DOUBLE AS all_contests_overvotes,
               NULL::DOUBLE AS all_contests_undervotes,
               CAST({top_residual} AS DOUBLE) AS top_contest_residual_votes,
               CAST({top_residual / 100.0} AS DOUBLE) AS top_contest_residual_vote_rate,
               100.0 AS all_contests_residual_votes,
               0.1 AS all_contests_residual_vote_rate
    """
    with duckdb.connect() as con:
        assert (
            con.execute(query.replace("${object}", f"({row})")).fetchone()[0] == expected_violations
        )


@pytest.mark.parametrize(
    ("residual", "expected_violations"),
    [
        (0.0, 1),
        (10.5, 1),
        (11.0, 1),
        (11.5, 1),
        (12.0, 1),  # exact-pin: over >= 1 => under <= 11
        (12.5, 0),
        (13.0, 0),
    ],
)
def test_mart8_contract_overvotes_k11_rejects_exact_pin_12(
    residual: float, expected_violations: int
) -> None:
    contract = json.loads(
        (ROOT / "answers/contracts/mart_8_cd_rollups_cvr_forensics.json").read_text()
    )
    query = next(
        rule["query"] for rule in contract["schema"][0]["quality"] if rule["id"] == "overvotes_k11"
    )
    row = f"""
        SELECT true AS is_suppressed,
               NULL::DOUBLE AS cvr_overvotes,
               NULL::DOUBLE AS cvr_undervotes,
               CAST({residual} AS DOUBLE) AS cvr_residual_votes,
               CAST({residual / 100.0} AS DOUBLE) AS cvr_residual_vote_rate
    """
    with duckdb.connect() as con:
        assert (
            con.execute(query.replace("${object}", f"({row})")).fetchone()[0] == expected_violations
        )


@pytest.mark.parametrize(
    ("residual", "expected_masked"),
    [
        (0.0, True),
        (10.5, True),
        (11.0, True),
        (11.5, True),
        (12.0, True),
        (12.5, False),
        (13.0, False),
    ],
)
def test_mart8_sql_masks_cvr_residual_le_12_and_keeps_gt_12(
    residual: float, expected_masked: bool
) -> None:
    sql = (ROOT / "answers/tables/mart_8_cd_rollups_cvr_forensics.sql").read_text(encoding="utf-8")
    rate = residual / 100.0
    with duckdb.connect() as con:
        add_functions(con, "share")
        con.execute('CREATE TABLE dim_state (state_fips VARCHAR, "State_Abbr" VARCHAR)')
        con.execute("INSERT INTO dim_state VALUES ('24', 'MD')")
        con.execute(
            """
            CREATE TABLE district_rates (
                "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, metric_name VARCHAR,
                aggregation_mode VARCHAR, weight_basis VARCHAR, n_counties_total BIGINT,
                n_unsplit_counties BIGINT, n_split_counties BIGINT, exact_share DOUBLE,
                has_split_counties BOOLEAN, requires_manski_bounds BOOLEAN,
                answered_people_share DOUBLE, cd_metric_lower DOUBLE,
                cd_metric_weighted_est DOUBLE, cd_metric_upper DOUBLE,
                manski_bound_width DOUBLE, cd_denom_weighted_est DOUBLE,
                cd_metric_point_safe DOUBLE, cd_aggregation_grain VARCHAR,
                vcu_unit_count BIGINT, das_small_area_risk_flag BOOLEAN
            )
            """
        )
        con.execute(
            """
            CREATE TABLE district_precincts (
                "Year" BIGINT, congress BIGINT, cd_geoid VARCHAR, weight_basis VARCHAR,
                join_level VARCHAR, is_covered BOOLEAN, precincts BIGINT, votes DOUBLE,
                other_votes DOUBLE, county_allocated DOUBLE, other_min DOUBLE, geo_max DOUBLE,
                other_max DOUBLE, geo_min DOUBLE, adults DOUBLE, small_precincts BIGINT,
                race_vintage VARCHAR
            )
            """
        )
        con.execute('CREATE TABLE precinct_quality ("State_Abbr" VARCHAR, status VARCHAR)')
        con.execute(
            """
            CREATE TABLE district_ballot_records AS
            SELECT 2024 AS "Year", 119 AS congress, '2406' AS cd_geoid,
                   'cvr_forensics_only' AS metric_name, 'cvr_only' AS aggregation_mode,
                   'block_vap_2020' AS weight_basis, 1 AS n_counties_total,
                   1 AS n_unsplit_counties, 0 AS n_split_counties,
                   1.0 AS exact_share, false AS has_split_counties,
                   false AS requires_manski_bounds, 'county' AS cd_aggregation_grain,
                   100.0 AS cvr_ballot_contest_evaluations,
                   CAST(NULL AS DOUBLE) AS cvr_undervotes,
                   CAST(NULL AS DOUBLE) AS cvr_overvotes,
                   CAST(? AS DOUBLE) AS cvr_residual_votes,
                   CAST(? AS DOUBLE) AS cvr_residual_vote_rate,
                   1.0 AS cvr_observed_vap_share,
                   CAST(NULL AS DOUBLE) AS cvr_rcv_ballots_cast,
                   CAST(NULL AS DOUBLE) AS cvr_rcv_exhausted_ballots,
                   CAST(NULL AS DOUBLE) AS cvr_rcv_exhaustion_rate,
                   'silver_official_md' AS cvr_sources,
                   'all_contests' AS cvr_contest_scope,
                   true AS has_hidden_overvotes
            """,
            [residual, rate],
        )
        got = con.execute(
            f"""
            SELECT is_suppressed, cvr_residual_votes, cvr_residual_vote_rate
            FROM ({sql})
            """
        ).fetchone()
    expected = (True, None, None) if expected_masked else (True, residual, rate)
    assert got == expected
