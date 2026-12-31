"""Exercise named single-race disclosure through promotion and the derived Silver audit."""

from __future__ import annotations

from pathlib import Path

from derived_fixtures import _write_derived_with_receipt
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.k11_disclosure_audit import audit_k11_small_cell_disclosure
from r2_silver_intake.k11_strata import suppress_sparse_strata


def cure(**changes) -> dict:
    return {
        "Year": 2024,
        "State_Abbr": "NC",
        "geo_id": "37001",
        "geo_level": "county",
        "return_channel_scope": "mail_only_excl_dropbox_uocava",
        "outcome_metric": "cure_completion_rate",
        "race_group": "A",
        "is_k11_suppressed": True,
        "denominator_n": None,
        "numerator_n": None,
        **changes,
    }


def audit(path: Path):
    return audit_k11_small_cell_disclosure(pq.ParquetFile(path), parquet_bytes=path.stat().st_size)


def test_cure_singleton_discloses_both_county_totals(tmp_path: Path):
    # A reader can assign both public domestic-mail counts to the only named group.
    funnel = {("37001", 2024, "domestic_mail"): (5, 1)}
    row = cure()
    assert funnel[row["geo_id"], row["Year"], "domestic_mail"] == (5, 1)
    path, _ = _write_derived_with_receipt(tmp_path, "disparities.parquet", [row])
    ok, reason, detail = audit(path)
    assert not ok and reason == "single_group_stratum_disclosure"
    assert detail["unsafe_strata"] == 1
    report = audit_silver_directory(tmp_path, require_receipts=True, workers=1)
    assert report["verdict"] == "FAIL"
    assert [f["gate"] for f in report["p0_failures"]] == [reason]


@pytest.mark.parametrize(
    "other",
    [
        {"geo_id": "37003"},
        {"Year": 2022},
        {"outcome_metric": "return_rate"},
        {"return_channel_scope": "all_mail"},
        {"race_group": "A"},
        {"denominator_n": 0, "is_k11_suppressed": False},
    ],
)
def test_duplicate_zero_or_different_stratum_is_no_companion(tmp_path: Path, other: dict):
    second = cure(**{"race_group": "B", **other})
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", [cure(), second])
    assert audit(path)[:2] == (False, "single_group_stratum_disclosure")


def test_other_flag_spelling_and_opaque_nc_rollover(tmp_path: Path):
    row = dict(
        Year=2024,
        county_fips_2022="37001",
        mail_channel="domestic_mail",
        race="A",
        ethnicity="B",
        k_suppressed=True,
        ballots_sent=None,
    )
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", [row])
    assert audit(path)[:2] == (False, "single_group_stratum_disclosure")
    row.update(race="ALL_SUPPRESSED", ethnicity="ALL_SUPPRESSED")
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", [row])
    assert audit(path)[0]


def test_suppress_whole_sparse_stratum_keeps_other_outcome_across_row_groups(tmp_path: Path):
    rows = [
        cure(),
        cure(outcome_metric="return_rate"),
        cure(outcome_metric="return_rate", race_group="B"),
    ]
    safe = suppress_sparse_strata(pa.Table.from_pylist(rows))
    assert safe.to_pylist() == rows[1:]
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", rows[1:], row_group_size=1)
    assert audit(path)[0]
    assert audit_silver_directory(tmp_path, require_receipts=True, workers=1)["verdict"] == "PASS"


@pytest.mark.parametrize("flag", [None, "false", 0])
def test_unknown_suppression_state_fails_closed(tmp_path: Path, flag):
    path, _ = _write_derived_with_receipt(
        tmp_path,
        "race.parquet",
        [cure(is_k11_suppressed=flag), cure(race_group="B", is_k11_suppressed=flag)],
    )
    assert audit(path)[:2] == (False, "k11_unverifiable_strata")


def test_visible_group_is_not_a_hidden_companion_for_county_totals(tmp_path: Path):
    second = cure(race_group="B", is_k11_suppressed=False, denominator_n=22, numerator_n=11)
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", [cure(), second])
    assert audit(path)[:2] == (False, "single_group_stratum_disclosure")
    assert suppress_sparse_strata(pa.Table.from_pylist([second, cure()])).num_rows == 0


def test_hidden_races_from_different_estimators_cannot_protect_each_other(tmp_path: Path):
    rows = [
        cure(race_group="A", estimator_method="self_reported_exact"),
        cure(race_group="B", estimator_method="birdie_tract_bg"),
    ]
    path, _ = _write_derived_with_receipt(tmp_path, "race.parquet", rows, row_group_size=1)
    ok, reason, detail = audit(path)
    assert not ok and reason == "single_group_stratum_disclosure"
    assert detail["unsafe_strata"] == 2
    assert suppress_sparse_strata(pa.Table.from_pylist(rows)).num_rows == 0
