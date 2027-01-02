"""Decision A3: <1% EAVS mail-rate tolerance with strict count exclusion (DuckDB + DocSpec parity)."""

from __future__ import annotations

from pathlib import Path
import shutil

import pyarrow as pa
import pytest
from test_answer_guards import _run_docspec
from test_rates import mail_rates, sql_of, with_counties

import answers


def _has_docspec() -> bool:
    return shutil.which(answers.DOCSPEC) is not None


def test_a3_mail_small_gap_rates_kept_and_counts_withheld(tmp_path: Path) -> None:
    """Counted + rejected < 1% above returned keeps EAVS rates while withholding derived ballot counts."""
    cases = [
        ("12049", 2024, 1200, 979, 979, 7),  # Hardee FL: counted == returned and rejected > 0
        ("41051", 2022, 1200, 1000, 990, 19),  # OR 2022: 0.9% too many
        ("50007", 2024, 23774, 11858, 11858, 27),  # VT 2024: 0.2% too many
        ("01001", 2024, 1200, 1000, 980, 20),  # Exact boundary: counted + rejected == returned
        ("01003", 2024, 1200, 1000, 990, 20),  # 1.0% too many -> withheld
    ]
    rates = mail_rates(cases)
    assert set(rates["01003"].values()) == {None}
    for place, sent, returned, rejected in (
        ("12049", 1200, 979, 7),
        ("41051", 1200, 1000, 19),
        ("50007", 23774, 11858, 27),
    ):
        assert rates[place]["eavs_mail_rejection_rate"] == pytest.approx(rejected / returned), place
        assert rates[place]["eavs_mail_return_rate"] == pytest.approx(returned / sent), place
        assert rates[place]["eavs_unreturned_mail_rate"] == pytest.approx(1 - returned / sent), (
            place
        )
        # Derived ballot counts stay strictly NULL whenever counted + rejected > returned.
        assert rates[place]["eavs_unreturned_mail_count"] is None, place
        assert rates[place]["estimated_unreturned_plus_rejected_mail"] is None, place

    assert rates["01001"]["eavs_mail_rejection_rate"] == pytest.approx(0.02)
    assert rates["01001"]["eavs_mail_return_rate"] == pytest.approx(1000 / 1200)
    assert rates["01001"]["eavs_unreturned_mail_count"] == pytest.approx(200.0)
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


def test_a3_multi_office_small_overage_withholds_strict_counts(tmp_path: Path) -> None:
    """Multi-office counties with a <1% overage town keep disclosed rates but withhold strict counts.

    Modeled on VT 50015 / NH 33011: Town A has <1% overage (200 returned, 200 counted, 1 rejected ->
    0.5% overage) while Town B has slack (200 returned, 190 counted, 1 rejected -> slack -9), so the
    county sum satisfies counted + rejected <= returned (392 <= 400). Both strict counts must still
    be NULL while disclosed rates stay populated.
    """
    offices = [
        # VT 50015-like: Town A (<1% overage) + Town B (slack -9); county sum 392 <= 400.
        ("50015", 2024, 250, 200, 200, 1, 1000),
        ("50015", 2024, 250, 200, 190, 1, 1000),
        # NH 33011-like: small <1% overage town + large clean town; county sum 2111 <= 2200.
        ("33011", 2024, 250, 200, 200, 1, 500),
        ("33011", 2024, 2500, 2000, 1900, 10, 9500),
        # Clean multi-office control: both strict counts stay populated.
        ("50017", 2024, 250, 200, 190, 1, 1000),
        ("50017", 2024, 250, 200, 190, 1, 1000),
    ]
    rates = mail_rates(offices)

    for fips, sent, ret, rej in (("50015", 500, 400, 2), ("33011", 2750, 2200, 11)):
        row = rates[fips]
        assert row["eavs_mail_rejection_rate"] == pytest.approx(rej / ret), fips
        assert row["eavs_mail_return_rate"] == pytest.approx(ret / sent), fips
        assert row["eavs_unreturned_mail_rate"] == pytest.approx(1 - ret / sent), fips
        assert row["eavs_unreturned_mail_count"] is None, fips
        assert row["estimated_unreturned_plus_rejected_mail"] is None, fips

    clean = rates["50017"]
    assert clean["eavs_mail_rejection_rate"] == pytest.approx(2 / 400)
    assert clean["eavs_mail_return_rate"] == pytest.approx(400 / 500)
    assert clean["eavs_unreturned_mail_count"] == pytest.approx(100.0)
    assert clean["estimated_unreturned_plus_rejected_mail"] == pytest.approx(102.0)

    # Excluded >=1% overage minority town with cure data must NOT leak overage from cure_success
    # into eavs_unreturned_mail_count (it is already excluded from returned/rejected as is_unsure).
    con = with_counties(
        [
            {
                "county_fips_2022": "33015",
                "State_Abbr": "NH",
                "voters": 9000,
                "mail_trans_tot": 1200,
                "mail_ret": 1000,
                "mail_count": 900,
                "mail_rej_tot": 50,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
            {
                "county_fips_2022": "33015",
                "State_Abbr": "NH",
                "voters": 900,
                "mail_trans_tot": 520,
                "mail_ret": 100,
                "mail_count": 100,
                "mail_rej_tot": 20,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
            {
                "county_fips_2022": "50015",
                "State_Abbr": "VT",
                "voters": 1000,
                "mail_trans_tot": 250,
                "mail_ret": 200,
                "mail_count": 200,
                "mail_rej_tot": 1,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
            {
                "county_fips_2022": "50015",
                "State_Abbr": "VT",
                "voters": 1000,
                "mail_trans_tot": 250,
                "mail_ret": 200,
                "mail_count": 190,
                "mail_rej_tot": 1,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
            {
                "county_fips_2022": "50017",
                "State_Abbr": "VT",
                "voters": 1000,
                "mail_trans_tot": 250,
                "mail_ret": 200,
                "mail_count": 190,
                "mail_rej_tot": 1,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
            {
                "county_fips_2022": "50017",
                "State_Abbr": "VT",
                "voters": 1000,
                "mail_trans_tot": 250,
                "mail_ret": 200,
                "mail_count": 190,
                "mail_rej_tot": 1,
                "mail_cure_tot": 10,
                "mail_cure_count": 2,
            },
        ]
    )
    key = '"Year" BIGINT, county_fips_2022 VARCHAR'
    con.execute(f"""
        CREATE TABLE state_survey_ratios ("Year" BIGINT, "State_Abbr" VARCHAR, mail_cure_success_rate DOUBLE,
          mail_cure_rejection_rate DOUBLE, cured_share_of_returned_mail DOUBLE,
          mail_cure_share_sum_exceeds_one_flag BOOLEAN);
        CREATE TABLE state_mail_ballots ({key}, state_admin_mail_source VARCHAR, state_admin_mail_channel VARCHAR,
          state_admin_mail_sent DOUBLE, state_admin_mail_returned DOUBLE, state_admin_mail_accepted DOUBLE,
          state_admin_mail_rejected DOUBLE, state_admin_mail_cured DOUBLE);
        CREATE TABLE postal_service ({key}, usps_spm_on_time_pct DOUBLE);
        CREATE TABLE mail_ballot_tracking ({key}, mail_funnel_channel VARCHAR);
        CREATE TABLE usps_rto_county_exposure_2026 (county_fips_2022 VARCHAR, rto_gt50mi_res_share DOUBLE,
          res_weighted_dist_to_hub_miles DOUBLE, is_rto_gt50mi_majority_county BOOLEAN,
          imb_probe_sampling_stratum VARCHAR);
        CREATE TABLE law_in_force ("Year" BIGINT, "State_Abbr" VARCHAR, lif_mail_cure_flag BOOLEAN)""")

    duck_rows = {
        r[0]: r[1:]
        for r in con.sql(
            f"""SELECT county_fips_2022, eavs_mail_return_rate, eavs_mail_rejection_rate,
                       eavs_unreturned_mail_count, estimated_unreturned_plus_rejected_mail
                FROM ({sql_of("mart_2_mail_rejection_lost_votes")})"""
        ).fetchall()
    }
    assert duck_rows["33015"] == (pytest.approx(1000 / 1200), pytest.approx(50 / 1000), 200.0, None)
    assert duck_rows["50015"] == (pytest.approx(400 / 500), pytest.approx(2 / 400), None, None)
    assert duck_rows["50017"] == (pytest.approx(400 / 500), pytest.approx(2 / 400), 100.0, 102.0)

    if _has_docspec():
        input_names = (
            "county_rows",
            "jurisdictions",
            "ct_county_shares",
            "split_cities",
            "office_errors",
            "county_errors",
            "state_errors",
            "state_survey_ratios",
            "state_mail_ballots",
            "postal_service",
            "mail_ballot_tracking",
            "usps_rto_county_exposure_2026",
            "law_in_force",
        )
        tables = {t: con.table(t).to_arrow_table() for t in input_names}
        steps = [
            answers.table_step(n)[0]
            for n in (
                "county_totals",
                "county_unmarked_rows",
                "county_rate_rows",
                "county_rates",
                "mart_2_mail_rejection_lost_votes",
            )
        ]
        cols = [
            "county_fips_2022",
            "eavs_mail_return_rate",
            "eavs_mail_rejection_rate",
            "eavs_unreturned_mail_count",
            "estimated_unreturned_plus_rejected_mail",
        ]
        out = _run_docspec(
            tmp_path,
            tables,
            steps,
            [("mart_2_mail_rejection_lost_votes", cols, ["county_fips_2022"])],
        )
        ds = {r["county_fips_2022"]: r for r in out["mart_2_mail_rejection_lost_votes"]}
        assert ds["33015"]["eavs_mail_return_rate"] == pytest.approx(1000 / 1200)
        assert ds["33015"]["eavs_unreturned_mail_count"] == pytest.approx(200.0)
        assert ds["33015"]["estimated_unreturned_plus_rejected_mail"] is None
        assert ds["50015"]["eavs_mail_return_rate"] == pytest.approx(400 / 500)
        assert ds["50015"]["eavs_mail_rejection_rate"] == pytest.approx(2 / 400)
        assert ds["50015"]["eavs_unreturned_mail_count"] is None
        assert ds["50015"]["estimated_unreturned_plus_rejected_mail"] is None
        assert ds["50017"]["eavs_mail_return_rate"] == pytest.approx(400 / 500)
        assert ds["50017"]["eavs_mail_rejection_rate"] == pytest.approx(2 / 400)
        assert ds["50017"]["eavs_unreturned_mail_count"] == pytest.approx(100.0)
        assert ds["50017"]["estimated_unreturned_plus_rejected_mail"] == pytest.approx(102.0)
