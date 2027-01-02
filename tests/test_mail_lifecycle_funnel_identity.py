"""Tests for mail_lifecycle_funnel_7state.funnel_identity_ok and state-total preservation (V4-11-M3)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_answer_tables import _duck_answer_sql, add_functions
from test_survey_oom_parity import _find_docspec

import answers

ROOT = Path(__file__).resolve().parents[1]
FUNNEL_CONTRACT = json.loads(
    (ROOT / "answers/contracts/mail_lifecycle_funnel_7state.json").read_text()
)
FUNNEL_RULES = {
    r["id"]: r["query"] for r in FUNNEL_CONTRACT["schema"][0]["quality"] if r["type"] == "sql"
}
STATE_CONTRACT = json.loads((ROOT / "answers/contracts/mail_ballot_state_totals.json").read_text())
STATE_RULES = {r["id"]: r["query"] for r in STATE_CONTRACT["schema"][0]["quality"]}

RATE_AND_ARRIVAL_COLS = (
    "return_rate",
    "counted_rate_of_returned",
    "rejection_rate_of_returned",
    "postal_late_share_of_returned",
    "signature_mismatch_share_of_returned",
    "envelope_objective_share_of_returned",
    "cure_resolution_rate",
    "arrival_share_by_t7",
    "arrival_share_by_t3",
    "arrival_share_by_t1",
    "arrival_share_by_t0",
    "arrival_share_post_t0",
)

MAIL_BALLOT_TOTALS_SCHEMA = pa.schema(
    [
        ("Year", pa.int64()),
        ("election_id", pa.string()),
        ("election_date", pa.string()),
        ("State_Abbr", pa.string()),
        ("county_fips_2022", pa.string()),
        ("county_name", pa.string()),
        ("mail_channel", pa.string()),
        ("issuance_regime", pa.string()),
        ("source_granularity", pa.string()),
        ("source_dataset_id", pa.string()),
        ("requested", pa.float64()),
        ("issued", pa.float64()),
        ("mailed", pa.float64()),
        ("returned", pa.float64()),
        ("flagged", pa.float64()),
        ("cured", pa.float64()),
        ("substituted", pa.float64()),
        ("counted", pa.float64()),
        ("rejected", pa.float64()),
        ("undeliverable", pa.float64()),
        ("spoiled", pa.float64()),
        ("outstanding", pa.float64()),
        ("excluded_dropbox", pa.float64()),
        ("excluded_uocava", pa.float64()),
        ("late", pa.float64()),
        ("signature", pa.float64()),
        ("unsigned", pa.float64()),
        ("envelope", pa.float64()),
        ("other", pa.float64()),
        ("dated", pa.int64()),
        ("by_t7", pa.float64()),
        ("by_t3", pa.float64()),
        ("by_t1", pa.float64()),
        ("by_t0", pa.float64()),
        ("after_t0", pa.float64()),
        ("days_out", pa.float64()),
    ]
)


def _base_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "Year": 2026,
        "election_id": "2026_general",
        "election_date": "2026-11-03",
        "State_Abbr": "NV",
        "county_fips_2022": "32031",
        "county_name": "WASHOE COUNTY",
        "mail_channel": "domestic_mail",
        "issuance_regime": "universal_mail",
        "source_granularity": "county_k11_aggregate",
        "source_dataset_id": "nv_washoe_mail_k11_2026_general",
        "requested": None,
        "issued": None,
        "mailed": None,
        "returned": None,
        "flagged": None,
        "cured": None,
        "substituted": None,
        "counted": None,
        "rejected": None,
        "undeliverable": None,
        "spoiled": None,
        "outstanding": None,
        "excluded_dropbox": None,
        "excluded_uocava": None,
        "late": None,
        "signature": None,
        "unsigned": None,
        "envelope": None,
        "other": None,
        "dated": None,
        "by_t7": None,
        "by_t3": None,
        "by_t1": None,
        "by_t0": None,
        "after_t0": None,
        "days_out": None,
    }
    row.update(overrides)
    return row


def _eval_funnel(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    with duckdb.connect() as con:
        add_functions(con, "share")
        tbl = pa.Table.from_pylist(rows, schema=MAIL_BALLOT_TOTALS_SCHEMA)
        con.register("mail_ballot_totals", tbl)
        con.execute(
            f"CREATE TABLE mail_lifecycle_funnel_7state AS "
            f"{_duck_answer_sql('mail_lifecycle_funnel_7state')}"
        )
        assert con.execute(
            FUNNEL_RULES["funnel_rates_require_consistent_counts"].replace(
                "${object}", "mail_lifecycle_funnel_7state"
            )
        ).fetchone() == (0,)
        cur = con.execute("SELECT * FROM mail_lifecycle_funnel_7state")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


@pytest.mark.parametrize(
    "label,overrides",
    [
        ("washoe_all_null", {}),
        (
            "pa_ballot_panel_all_null",
            {
                "State_Abbr": "PA",
                "county_fips_2022": "42001",
                "county_name": "ADAMS COUNTY",
                "mail_channel": "mail_combined_unsplit",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "source_dataset_id": "pa_sure_mail_status_reasons_2026g",
            },
        ),
        (
            "ga_only_excluded_uocava",
            {
                "State_Abbr": "GA",
                "county_fips_2022": "13121",
                "county_name": "FULTON COUNTY",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "excluded_uocava": 0.0,
            },
        ),
        (
            "me_only_excluded_dropbox",
            {
                "State_Abbr": "ME",
                "county_fips_2022": "23005",
                "county_name": "CUMBERLAND COUNTY",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "excluded_dropbox": 0.0,
            },
        ),
        (
            "nc_only_excluded_channels",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37183",
                "county_name": "WAKE COUNTY",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "excluded_dropbox": 0.0,
                "excluded_uocava": 0.0,
            },
        ),
        (
            "non_identity_cols_only",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37185",
                "county_name": "WARREN COUNTY",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "substituted": 25.0,
                "undeliverable": 12.0,
                "spoiled": 15.0,
                "outstanding": 40.0,
            },
        ),
    ],
)
def test_all_null_suppressed_rows_are_null_not_stamped_identity_ok(
    label: str, overrides: dict[str, object]
) -> None:
    (out,) = _eval_funnel([_base_row(**overrides)])
    assert out["funnel_identity_ok"] is None, label
    assert all(out[c] is None for c in RATE_AND_ARRIVAL_COLS), label


def test_funnel_contract_rule_rejects_mismatched_three_valued_identity() -> None:
    rule = FUNNEL_RULES["funnel_rates_require_consistent_counts"]
    with duckdb.connect() as con:
        add_functions(con, "share")
        rows = [
            _base_row(),
            _base_row(county_fips_2022="37001", State_Abbr="NC", mailed=100.0),
            _base_row(county_fips_2022="37003", State_Abbr="NC", by_t0=0.5),
        ]
        con.register(
            "mail_ballot_totals", pa.Table.from_pylist(rows, schema=MAIL_BALLOT_TOTALS_SCHEMA)
        )
        con.execute(f"CREATE TABLE funnel AS {_duck_answer_sql('mail_lifecycle_funnel_7state')}")
        assert con.execute(rule.replace("${object}", "funnel")).fetchone() == (0,)

        # All-NULL row stamped TRUE must fail contract check.
        bad_true = (
            "(SELECT * REPLACE (true AS funnel_identity_ok) FROM funnel "
            "WHERE county_fips_2022 = '32031')"
        )
        assert con.execute(rule.replace("${object}", bad_true)).fetchone() == (1,)

        # Non-null stage row stamped NULL must fail contract check.
        bad_stage_null = (
            "(SELECT * REPLACE (CAST(NULL AS BOOLEAN) AS funnel_identity_ok) FROM funnel "
            "WHERE county_fips_2022 = '37001')"
        )
        assert con.execute(rule.replace("${object}", bad_stage_null)).fetchone() == (1,)

        # Non-null arrival-share row stamped NULL must fail contract check.
        bad_arr_null = (
            "(SELECT * REPLACE (CAST(NULL AS BOOLEAN) AS funnel_identity_ok) FROM funnel "
            "WHERE county_fips_2022 = '37003')"
        )
        assert con.execute(rule.replace("${object}", bad_arr_null)).fetchone() == (1,)


@pytest.mark.parametrize(
    "label,overrides,expected_ok,expected_return_rate",
    [
        (
            "full_consistent",
            {
                "State_Abbr": "FL",
                "county_fips_2022": "12086",
                "mail_channel": "mail_combined_unsplit",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "eavs_section_c_county",
                "requested": 1000.0,
                "issued": 1000.0,
                "mailed": 1000.0,
                "returned": 800.0,
                "counted": 760.0,
                "rejected": 40.0,
            },
            True,
            0.8,
        ),
        (
            "partial_eavs_no_req_no_issued",
            {
                "State_Abbr": "FL",
                "county_fips_2022": "12086",
                "mail_channel": "mail_combined_unsplit",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "eavs_section_c_county",
                "mailed": 1000.0,
                "returned": 800.0,
                "counted": 760.0,
                "rejected": 40.0,
            },
            True,
            0.8,
        ),
        (
            "partial_pa_dos_no_rejected",
            {
                "State_Abbr": "PA",
                "county_fips_2022": "42101",
                "mail_channel": "mail_combined_unsplit",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "county_admin_aggregate",
                "requested": 500.0,
                "issued": 500.0,
                "mailed": 500.0,
                "returned": 400.0,
                "counted": 380.0,
            },
            True,
            0.8,
        ),
        (
            "partial_nc_cured_only",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37001",
                "issuance_regime": "no_excuse_absentee",
                "source_granularity": "ballot_level_panel",
                "cured": 20.0,
                "substituted": 15.0,
            },
            True,
            None,
        ),
        (
            "violated_counted_plus_rejected_gt_returned",
            {
                "State_Abbr": "FL",
                "county_fips_2022": "12049",
                "source_granularity": "eavs_section_c_county",
                "mailed": 1000.0,
                "returned": 979.0,
                "counted": 979.0,
                "rejected": 7.0,
            },
            False,
            None,
        ),
        (
            "violated_returned_gt_mailed",
            {
                "State_Abbr": "FL",
                "county_fips_2022": "12011",
                "source_granularity": "eavs_section_c_county",
                "mailed": 500.0,
                "returned": 501.0,
            },
            False,
            None,
        ),
        (
            "violated_issued_gt_requested",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37003",
                "source_granularity": "ballot_level_panel",
                "requested": 100.0,
                "issued": 120.0,
            },
            False,
            None,
        ),
        (
            "violated_cured_gt_flagged",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37005",
                "source_granularity": "ballot_level_panel",
                "flagged": 15.0,
                "cured": 20.0,
            },
            False,
            None,
        ),
        (
            "violated_arrival_share_gt_1",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37007",
                "source_granularity": "ballot_level_panel",
                "by_t0": 1.05,
            },
            False,
            None,
        ),
        (
            "violated_arrival_share_lt_0",
            {
                "State_Abbr": "NC",
                "county_fips_2022": "37009",
                "source_granularity": "ballot_level_panel",
                "by_t7": -0.01,
            },
            False,
            None,
        ),
    ],
)
def test_funnel_identity_ok_consistent_partial_and_violated_rows(
    label: str,
    overrides: dict[str, object],
    expected_ok: bool,
    expected_return_rate: float | None,
) -> None:
    (out,) = _eval_funnel([_base_row(**overrides)])
    assert out["funnel_identity_ok"] is expected_ok, label
    assert out["return_rate"] == expected_return_rate, label
    if not expected_ok:
        assert all(out[c] is None for c in RATE_AND_ARRIVAL_COLS), label


def test_state_totals_preserve_suppressed_all_null_states_and_reject_conflicts() -> None:
    rows = [
        # GA: all 3 counties suppressed (all-NULL -> funnel_identity_ok=False), clean raw totals.
        _base_row(
            State_Abbr="GA",
            county_fips_2022="13001",
            source_granularity="ballot_level_panel",
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="GA",
            county_fips_2022="13003",
            source_granularity="ballot_level_panel",
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="GA",
            county_fips_2022="13005",
            source_granularity="ballot_level_panel",
            excluded_uocava=0.0,
        ),
        # NC: 1 shown + 2 all-NULL suppressed counties, clean raw totals.
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37001",
            source_granularity="ballot_level_panel",
            requested=1000.0,
            issued=1000.0,
            mailed=1000.0,
            returned=800.0,
            counted=750.0,
            rejected=50.0,
        ),
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37003",
            source_granularity="ballot_level_panel",
            excluded_dropbox=0.0,
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37005",
            source_granularity="ballot_level_panel",
            excluded_dropbox=0.0,
            excluded_uocava=0.0,
        ),
        # ME: 2 all-NULL suppressed counties, clean raw totals.
        _base_row(
            State_Abbr="ME",
            county_fips_2022="23001",
            source_granularity="ballot_level_panel",
            excluded_dropbox=0.0,
        ),
        _base_row(
            State_Abbr="ME",
            county_fips_2022="23003",
            source_granularity="ballot_level_panel",
            excluded_dropbox=0.0,
        ),
        # PA: 1 shown + 1 partial-count violation (issued > requested only!) -> MUST flip counts_fit=False.
        _base_row(
            State_Abbr="PA",
            county_fips_2022="42001",
            source_granularity="ballot_level_panel",
            requested=1000.0,
            issued=1000.0,
            mailed=1000.0,
            returned=800.0,
            counted=750.0,
            rejected=50.0,
        ),
        _base_row(
            State_Abbr="PA",
            county_fips_2022="42003",
            source_granularity="ballot_level_panel",
            requested=100.0,
            issued=150.0,
        ),
        # FL: 1 shown + 1 arrival-share-only violation (by_t0=1.05, all 8 stages NULL!) ->
        # funnel_identity_ok MUST be FALSE (not NULL) even though output masks arrival_share_by_t0
        # to NULL, forcing counts_fit=False and tripping fits_the_counties if bypassed.
        _base_row(
            State_Abbr="FL",
            county_fips_2022="12086",
            source_granularity="eavs_section_c_county",
            mailed=1000.0,
            returned=800.0,
            counted=760.0,
            rejected=40.0,
        ),
        _base_row(
            State_Abbr="FL",
            county_fips_2022="12049",
            source_granularity="eavs_section_c_county",
            by_t0=1.05,
        ),
        # OR: 1 shown + 1 arrival-share-only violation (by_t7=-0.01, all 8 stages NULL!) -> FALSE.
        _base_row(
            State_Abbr="OR",
            county_fips_2022="41001",
            source_granularity="ballot_level_panel",
            mailed=1000.0,
            returned=800.0,
            counted=760.0,
            rejected=40.0,
        ),
        _base_row(
            State_Abbr="OR",
            county_fips_2022="41003",
            source_granularity="ballot_level_panel",
            by_t7=-0.01,
        ),
        # ME extra county with non-identity cols only -> NULL, keeps ME counts_fit=True.
        _base_row(
            State_Abbr="ME",
            county_fips_2022="23005",
            source_granularity="ballot_level_panel",
            substituted=25.0,
            undeliverable=12.0,
            spoiled=15.0,
            outstanding=40.0,
        ),
    ]
    with duckdb.connect() as con:
        add_functions(con, "enough_voters", "enough_left_over", "share")
        con.register(
            "mail_ballot_totals", pa.Table.from_pylist(rows, schema=MAIL_BALLOT_TOTALS_SCHEMA)
        )
        con.execute(
            f"CREATE TABLE mail_lifecycle_funnel_7state AS "
            f"{_duck_answer_sql('mail_lifecycle_funnel_7state')}"
        )
        con.execute("""
            CREATE TABLE mail_ballots_by_status AS SELECT * FROM (VALUES
              ('GA', 2026, '2026_general', 'domestic_mail', 3000.0, 2400.0, 2280.0, 120.0, true),
              ('ME', 2026, '2026_general', 'domestic_mail', 1500.0, 1200.0, 1140.0, 60.0, true),
              ('PA', 2026, '2026_general', 'domestic_mail', 2000.0, 1600.0, 1500.0, 100.0, true),
              ('FL', 2026, '2026_general', 'domestic_mail', 2000.0, 1600.0, 1500.0, 100.0, true),
              ('OR', 2026, '2026_general', 'domestic_mail', 2000.0, 1600.0, 1500.0, 100.0, true)
            ) t("State_Abbr", "Year", election_id, mail_channel, state_mailed, state_returned,
                state_counted, state_rejected, state_counts_fit);
            CREATE TABLE north_carolina_mail_ballots AS SELECT * FROM (VALUES
              (2026, 'domestic_mail', 3000.0, 2400.0, 2280.0, 120.0)
            ) t("Year", mail_channel, ballots_sent, ballots_returned, ballots_accepted,
                ballots_rejected_total);
        """)
        con.execute(
            f"CREATE TABLE mail_ballot_state_totals AS "
            f"{_duck_answer_sql('mail_ballot_state_totals')}"
        )
        # All 3 GA, 3 ME, 2 suppressed NC have funnel_identity_ok IS NULL.
        assert con.execute(
            "SELECT count(*) FROM mail_lifecycle_funnel_7state "
            "WHERE \"State_Abbr\" IN ('GA', 'ME') AND funnel_identity_ok IS NOT NULL"
        ).fetchone() == (0,)
        # Arrival-share-only conflicts retain funnel_identity_ok=FALSE even with masked outputs.
        assert con.execute(
            "SELECT county_fips_2022, funnel_identity_ok, arrival_share_by_t0, arrival_share_by_t7 "
            "FROM mail_lifecycle_funnel_7state WHERE county_fips_2022 IN ('12049', '41003') "
            "ORDER BY 1"
        ).fetchall() == [("12049", False, None, None), ("41003", False, None, None)]
        for name, query in STATE_RULES.items():
            assert con.execute(
                query.replace("${object}", "mail_ballot_state_totals")
            ).fetchone() == (0,), name

        got = {
            r[0]: r[1:]
            for r in con.execute("""
                SELECT "State_Abbr", counts_fit, ballots_sent, ballots_returned,
                       ballots_counted, ballots_rejected, return_rate, rejection_rate
                FROM mail_ballot_state_totals
            """).fetchall()
        }
        assert got["GA"] == (True, 3000, 2400, 2280, 120, 0.8, 0.05)
        assert got["ME"] == (True, 1500, 1200, 1140, 60, 0.8, 0.05)
        assert got["NC"] == (True, 3000, 2400, 2280, 120, 0.8, 0.05)
        assert got["PA"] == (False, None, None, None, None, None, None)
        assert got["FL"] == (False, None, None, None, None, None, None)
        assert got["OR"] == (False, None, None, None, None, None, None)

        # Planted negative control: forcing PA/FL/OR counts_fit=True MUST fail fits_the_counties.
        for bad_st in ("PA", "FL", "OR"):
            bad = (
                f"(SELECT * REPLACE (true AS counts_fit) FROM mail_ballot_state_totals "
                f"WHERE \"State_Abbr\" = '{bad_st}')"
            )
            assert con.execute(
                STATE_RULES["fits_the_counties"].replace("${object}", bad)
            ).fetchone() == (1,), bad_st

        # Planted negative control: raw_counts_fit=False still suppresses all-NULL GA state totals.
        con.execute(
            "UPDATE mail_ballots_by_status SET state_counts_fit = false WHERE \"State_Abbr\" = 'GA'"
        )
        ga_bad = con.execute(
            f"SELECT counts_fit, ballots_sent FROM ({_duck_answer_sql('mail_ballot_state_totals')}) "
            "WHERE \"State_Abbr\" = 'GA'"
        ).fetchone()
        assert ga_bad == (False, None)


def test_funnel_identity_docspec_datafusion_parity(tmp_path: Path) -> None:
    docspec = _find_docspec()
    if docspec is None:
        pytest.skip("docspec binary not available")
    in_path = tmp_path / "mail_ballot_totals.parquet"
    out_path = tmp_path / "mail_lifecycle_funnel_7state.parquet"
    rows = [
        _base_row(),
        _base_row(
            State_Abbr="GA",
            county_fips_2022="13001",
            source_granularity="ballot_level_panel",
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="GA",
            county_fips_2022="13003",
            source_granularity="ballot_level_panel",
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="FL",
            county_fips_2022="12086",
            source_granularity="eavs_section_c_county",
            mailed=1000.0,
            returned=800.0,
            counted=760.0,
            rejected=40.0,
        ),
        _base_row(
            State_Abbr="FL",
            county_fips_2022="12049",
            source_granularity="eavs_section_c_county",
            by_t0=1.05,
        ),
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37001",
            source_granularity="ballot_level_panel",
            mailed=100.0,
        ),
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37003",
            source_granularity="ballot_level_panel",
            by_t0=0.5,
        ),
        _base_row(
            State_Abbr="NC",
            county_fips_2022="37005",
            source_granularity="ballot_level_panel",
            excluded_dropbox=0.0,
            excluded_uocava=0.0,
        ),
        _base_row(
            State_Abbr="OR",
            county_fips_2022="41001",
            source_granularity="ballot_level_panel",
            by_t7=-0.01,
        ),
        _base_row(
            State_Abbr="PA",
            county_fips_2022="42001",
            source_granularity="eavs_section_c_county",
            mailed=1000.0,
            returned=979.0,
            counted=979.0,
            rejected=7.0,
        ),
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=MAIL_BALLOT_TOTALS_SCHEMA), in_path)
    status_path = tmp_path / "mail_ballots_by_status.parquet"
    nc_path = tmp_path / "north_carolina_mail_ballots.parquet"
    state_out_path = tmp_path / "mail_ballot_state_totals.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "State_Abbr": "GA",
                    "Year": 2026,
                    "election_id": "2026_general",
                    "mail_channel": "domestic_mail",
                    "state_mailed": 2000.0,
                    "state_returned": 1600.0,
                    "state_counted": 1500.0,
                    "state_rejected": 100.0,
                    "state_counts_fit": True,
                },
                {
                    "State_Abbr": "FL",
                    "Year": 2026,
                    "election_id": "2026_general",
                    "mail_channel": "domestic_mail",
                    "state_mailed": 2000.0,
                    "state_returned": 1600.0,
                    "state_counted": 1500.0,
                    "state_rejected": 100.0,
                    "state_counts_fit": True,
                },
            ]
        ),
        status_path,
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "Year": 2026,
                    "mail_channel": "domestic_mail",
                    "ballots_sent": 2000.0,
                    "ballots_returned": 1600.0,
                    "ballots_accepted": 1500.0,
                    "ballots_rejected_total": 100.0,
                }
            ]
        ),
        nc_path,
    )
    spec_path = tmp_path / "job.json"
    spec_path.write_text(
        json.dumps(
            {
                "id": "funnel_identity_parity",
                "scratch": str(tmp_path.resolve()),
                "functions": [{"path": str(answers.ROOT / "functions")}],
                "inputs": [
                    {
                        "kind": "parquet",
                        "name": "mail_ballot_totals",
                        "path": str(in_path.resolve()),
                    },
                    {
                        "kind": "parquet",
                        "name": "mail_ballots_by_status",
                        "path": str(status_path.resolve()),
                    },
                    {
                        "kind": "parquet",
                        "name": "north_carolina_mail_ballots",
                        "path": str(nc_path.resolve()),
                    },
                ],
                "steps": [
                    {
                        "name": "mail_lifecycle_funnel_7state",
                        "sql": (
                            ROOT / "answers/tables/mail_lifecycle_funnel_7state.sql"
                        ).read_text(),
                        "materialize": True,
                    },
                    {
                        "name": "mail_ballot_state_totals",
                        "sql": (ROOT / "answers/tables/mail_ballot_state_totals.sql").read_text(),
                        "materialize": True,
                    },
                ],
                "outputs": [
                    {
                        "name": "mail_lifecycle_funnel_7state",
                        "path": str(out_path.resolve()),
                        "sql": (
                            "SELECT county_fips_2022, funnel_identity_ok, return_rate "
                            "FROM mail_lifecycle_funnel_7state"
                        ),
                        "settings": {
                            "profile": "whole",
                            "row_group_rows": 65536,
                            "order_by": ["county_fips_2022"],
                            "columns": ["county_fips_2022", "funnel_identity_ok", "return_rate"],
                            "dictionary_columns": [],
                            "delta_columns": [],
                            "key_column": None,
                            "created_by": "dad_data",
                            "footer_limit": 1 << 20,
                        },
                    },
                    {
                        "name": "mail_ballot_state_totals",
                        "path": str(state_out_path.resolve()),
                        "sql": (
                            'SELECT "State_Abbr", counts_fit, ballots_sent, '
                            '"State_Abbr" AS sort_0 '
                            "FROM mail_ballot_state_totals"
                        ),
                        "settings": {
                            "profile": "whole",
                            "row_group_rows": 65536,
                            "order_by": ["sort_0"],
                            "columns": ["State_Abbr", "counts_fit", "ballots_sent"],
                            "dictionary_columns": [],
                            "delta_columns": [],
                            "key_column": None,
                            "created_by": "dad_data",
                            "footer_limit": 1 << 20,
                        },
                    },
                ],
            }
        )
    )
    proc = subprocess.run(
        [docspec, "--limits", str(answers.HERE / "limits.json"), "job", "--spec", str(spec_path)],
        check=False,
        cwd=answers.ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    got = pq.read_table(out_path).to_pylist()
    assert got == [
        {"county_fips_2022": "12049", "funnel_identity_ok": False, "return_rate": None},
        {"county_fips_2022": "12086", "funnel_identity_ok": True, "return_rate": 0.8},
        {"county_fips_2022": "13001", "funnel_identity_ok": None, "return_rate": None},
        {"county_fips_2022": "13003", "funnel_identity_ok": None, "return_rate": None},
        {"county_fips_2022": "32031", "funnel_identity_ok": None, "return_rate": None},
        {"county_fips_2022": "37001", "funnel_identity_ok": True, "return_rate": None},
        {"county_fips_2022": "37003", "funnel_identity_ok": True, "return_rate": None},
        {"county_fips_2022": "37005", "funnel_identity_ok": None, "return_rate": None},
        {"county_fips_2022": "41001", "funnel_identity_ok": False, "return_rate": None},
        {"county_fips_2022": "42001", "funnel_identity_ok": False, "return_rate": None},
    ]
    state_got = pq.read_table(state_out_path).to_pylist()
    assert state_got == [
        {"State_Abbr": "FL", "counts_fit": False, "ballots_sent": None},
        {"State_Abbr": "GA", "counts_fit": True, "ballots_sent": 2000.0},
        {"State_Abbr": "NC", "counts_fit": True, "ballots_sent": 2000.0},
    ]
