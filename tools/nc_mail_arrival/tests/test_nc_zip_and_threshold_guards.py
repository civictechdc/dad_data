"""Unit and negative-control tests for k-threshold validation and NC ZIP member filtering."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any
import zipfile

import pandas as pd
import pyarrow.parquet as pq
import pytest

import reingest_nc_mail_dates as nc_mod


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Year": 2024,
                "election_date": "2024-11-05",
                "State_Abbr": "NC",
                "county_fips_2022": "37001",
                "county_name": "ALAMANCE",
                "mail_channel": "domestic_mail",
                "race": "WHITE",
                "ethnicity": "NOT HISPANIC OR NOT LATINO",
                "race_taxonomy_vintage": "state_voter_file_legacy",
                "ballots_sent": 20,
                "ballots_returned": 20,
                "ballots_accepted": 20,
                "ballots_cured": 0,
                "ballots_rejected_total": 0,
                "rej_postal_late": 0,
                "rej_signature_witness_envelope": 0,
                "arrived_post_eday": 0,
                "share_arrived_by_t7": 0.5,
                "share_arrived_by_t3": 0.8,
                "share_arrived_by_t1": 0.9,
                "share_arrived_by_t0": 1.0,
                "late_rejection_rate": 0.0,
                "signature_witness_defect_rate": 0.0,
            }
        ]
    )


@pytest.mark.parametrize("bad_threshold", [-5, 0, 1, 5, 10, True, False, 11.0, "11", None])
def test_invalid_threshold_fails_closed_on_non_empty_and_empty_df(bad_threshold: Any) -> None:
    """Reject thresholds < 11 and non-int types (incl. bool/float/str/None) before empty exit."""
    for df in (_sample_df(), _sample_df().iloc[0:0].copy()):
        with pytest.raises(ValueError):
            nc_mod.apply_k11_primary_and_complementary_suppression(
                df,
                stratum_cols=("Year", "county_fips_2022", "mail_channel"),
                primary_count_col="ballots_sent",
                secondary_count_col="ballots_returned",
                suppress_value_cols=nc_mod.NC_RACE_K11_SUPPRESS_VALUE_COLS,
                collapse_label_cols={"race": "ALL_SUPPRESSED", "ethnicity": "ALL_SUPPRESSED"},
                threshold=bad_threshold,
            )


@pytest.mark.parametrize("bad_min", [-1, 0, 1, 5, 10, True, False, 11.0, "11", None])
def test_validate_k_threshold_rejects_invalid_min_threshold(bad_min: Any) -> None:
    """Reject min_threshold < 11 and non-int types (including bool/float/str/None)."""
    with pytest.raises(ValueError):
        nc_mod.validate_k_threshold(11, min_threshold=bad_min)


@pytest.mark.parametrize("valid_threshold", [11, 15])
def test_valid_thresholds_succeed(valid_threshold: int) -> None:
    """Accept integer thresholds >= 11."""
    sup_df = nc_mod.apply_k11_primary_and_complementary_suppression(
        _sample_df(),
        stratum_cols=("Year", "county_fips_2022", "mail_channel"),
        primary_count_col="ballots_sent",
        secondary_count_col="ballots_returned",
        suppress_value_cols=nc_mod.NC_RACE_K11_SUPPRESS_VALUE_COLS,
        collapse_label_cols={"race": "ALL_SUPPRESSED", "ethnicity": "ALL_SUPPRESSED"},
        threshold=valid_threshold,
    )
    assert len(sup_df) == 1
    assert bool(sup_df.iloc[0]["k_suppressed"]) is False


def test_the_engine_refuses_a_rate_that_comes_without_its_count() -> None:
    """Without the count, nothing would tell the engine that the rate gives a small one away."""
    with pytest.raises(ValueError, match="Missing.*rej_postal_late"):
        nc_mod.apply_k11_primary_and_complementary_suppression(
            _sample_df().drop(columns="rej_postal_late"),
            stratum_cols=("Year", "county_fips_2022", "mail_channel"),
            primary_count_col="ballots_sent",
            suppress_value_cols=nc_mod.NC_RACE_K11_SUPPRESS_VALUE_COLS,
            subcount_rate_pairs=[("rej_postal_late", "late_rejection_rate")],
        )


@pytest.mark.parametrize(
    "ignored_member",
    [
        "__MACOSX/._absentee.csv",
        "__MACOSX/absentee.csv",
        "subdir/._absentee.txt",
        "._absentee.csv",
        r"__MACOSX\._absentee.csv",
        r"sub\._absentee.txt",
        "dir\\",
        "dir/absentee.csv/",
        ".DS_Store",
        "Thumbs.db",
    ],
)
def test_zip_filter_ignores_macos_forks_dirs_and_os_metadata(ignored_member: str) -> None:
    """Ignore AppleDouble forks, __MACOSX paths, directory entries, and OS metadata."""
    from zip_filters import is_ignored_zip_member, select_nc_zip_csv_members

    assert is_ignored_zip_member(ignored_member) is True
    assert select_nc_zip_csv_members([ignored_member]) == []


def test_zip_filter_selects_valid_csv_and_txt_preserving_original_names() -> None:
    """Select valid .csv/.txt members in sorted order without mangling backslash member names."""
    from zip_filters import select_nc_zip_csv_members

    namelist = [
        r"nested\absentee_win.csv",
        "__MACOSX/._absentee_2024.csv",
        "__MACOSX/absentee_2024.csv",
        "nested/ABSENTEE_2024.TXT",
        "subdir/._absentee.txt",
        "absentee_2024.csv",
        "dir/absentee.csv/",
        ".DS_Store",
        "Thumbs.db",
        "README.md",
    ]
    assert select_nc_zip_csv_members(namelist) == [
        "absentee_2024.csv",
        "nested/ABSENTEE_2024.TXT",
        r"nested\absentee_win.csv",
    ]


def test_stream_nc_absentee_source_skips_appledouble_and_dir_members(tmp_path: Path) -> None:
    """Ingest valid NC CSV from ZIP while skipping AppleDouble binary forks and dir entries."""
    zip_path = tmp_path / "nc_absentee_2024.zip"
    panel_pq = tmp_path / "panel.parquet"

    buf = io.StringIO()
    writer_csv = csv.DictWriter(
        buf,
        fieldnames=[
            "county_desc",
            "ncid",
            "ballot_req_type",
            "ballot_req_delivery_type",
            "ballot_rtn_status",
            "ballot_send_dt",
            "ballot_rtn_dt",
            "election_dt",
            "race_desc",
            "ethnicity_desc",
            "gender_code",
            "party_cd",
            "age",
        ],
    )
    writer_csv.writeheader()
    for i in range(15):
        writer_csv.writerow(
            {
                "county_desc": "ALAMANCE",
                "ncid": f"NC{i:06d}",
                "ballot_req_type": "MAIL",
                "ballot_req_delivery_type": "MAIL",
                "ballot_rtn_status": "ACCEPTED",
                "ballot_send_dt": "10/01/2024",
                "ballot_rtn_dt": "10/25/2024",
                "election_dt": "11/05/2024",
                "race_desc": "WHITE",
                "ethnicity_desc": "NOT HISPANIC OR NOT LATINO",
                "gender_code": "F",
                "party_cd": "UNA",
                "age": "42",
            }
        )
    valid_csv_bytes = buf.getvalue().encode("utf-8")
    appledouble_bytes = (
        b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        "
        b"county_desc,ncid,ballot_req_type,ballot_req_delivery_type\n"
        b"ALAMANCE,FAKE1,MAIL,MAIL\n"
    )

    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("data/absentee.csv/", b"")
        zf.writestr("win_dir\\", b"")
        zf.writestr("__MACOSX/._absentee_2024.csv", appledouble_bytes)
        zf.writestr(r"__MACOSX\._absentee_2024_win.csv", appledouble_bytes)
        zf.writestr("._absentee_2024.txt", appledouble_bytes)
        zf.writestr("absentee_2024.csv", valid_csv_bytes)
        zf.writestr(r"nested\win_absentee_2024.txt", valid_csv_bytes)

    acc = nc_mod._MailArrivalAccumulator()
    pq_writer = pq.ParquetWriter(panel_pq, nc_mod.PRIVATE_NC_PANEL_SCHEMA)
    try:
        diag = nc_mod.stream_nc_absentee_source(
            zip_path,
            year=2024,
            election_date_iso="2024-11-05",
            source_dataset_id="nc_absentee_2024g",
            pepper=b"unit-test-pepper",
            hmac_fn=lambda state, raw_id, *, pepper: f"{state}:{raw_id}",
            age_band_fn=lambda age: "40-44" if age else "UNKNOWN",
            writer=pq_writer,
            accumulator=acc,
        )
    finally:
        pq_writer.close()

    assert diag["rows_written"] == 30
    assert diag["mail_rows"] == 30
    assert diag["skipped_zip_member_count"] == 5
    table = pq.read_table(panel_pq)
    assert table.num_rows == 30

    county_df = acc.build_county_dataframe()
    race_df = acc.build_county_race_k11_dataframe()
    assert len(county_df) == 1
    assert int(county_df.iloc[0]["ballots_sent"]) == 30
    assert len(race_df) == 1
    assert bool(race_df.iloc[0]["k_suppressed"]) is False
    assert int(race_df.iloc[0]["ballots_sent"]) == 30


def _write_sample_absentee_csv(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer_csv = csv.DictWriter(
            fh,
            fieldnames=[
                "county_desc",
                "ncid",
                "ballot_req_type",
                "ballot_req_delivery_type",
                "ballot_rtn_status",
                "ballot_send_dt",
                "ballot_rtn_dt",
                "election_dt",
                "race_desc",
                "ethnicity_desc",
                "gender_code",
                "party_cd",
                "age",
            ],
        )
        writer_csv.writeheader()
        for i in range(count):
            writer_csv.writerow(
                {
                    "county_desc": "ALAMANCE",
                    "ncid": f"NC{i:06d}",
                    "ballot_req_type": "MAIL",
                    "ballot_req_delivery_type": "MAIL",
                    "ballot_rtn_status": "ACCEPTED",
                    "ballot_send_dt": "10/01/2024",
                    "ballot_rtn_dt": "10/25/2024",
                    "election_dt": "11/05/2024",
                    "race_desc": "WHITE",
                    "ethnicity_desc": "NOT HISPANIC OR NOT LATINO",
                    "gender_code": "F",
                    "party_cd": "UNA",
                    "age": "42",
                }
            )


def test_stream_nc_absentee_source_junk_only_zip_returns_zero_rows(tmp_path: Path) -> None:
    """Return rows_written=0 and skip count on ZIP containing only OS junk/dirs."""
    zip_path = tmp_path / "junk_only.zip"
    panel_pq = tmp_path / "junk_panel.parquet"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("data/", b"")
        zf.writestr("__MACOSX/._absentee.csv", b"\x00\x05\x16\x07fork")
        zf.writestr(".DS_Store", b"metadata")

    acc = nc_mod._MailArrivalAccumulator()
    pq_writer = pq.ParquetWriter(panel_pq, nc_mod.PRIVATE_NC_PANEL_SCHEMA)
    try:
        diag = nc_mod.stream_nc_absentee_source(
            zip_path,
            year=2024,
            election_date_iso="2024-11-05",
            source_dataset_id="nc_absentee_2024g",
            pepper=b"unit-test-pepper",
            hmac_fn=lambda state, raw_id, *, pepper: f"{state}:{raw_id}",
            age_band_fn=lambda age: "40-44" if age else "UNKNOWN",
            writer=pq_writer,
            accumulator=acc,
        )
    finally:
        pq_writer.close()

    assert diag["rows_written"] == 0
    assert diag["mail_rows"] == 0
    assert diag["skipped_zip_member_count"] == 3


def test_stream_nc_absentee_source_plain_csv_fallback(tmp_path: Path) -> None:
    """Stream an uncompressed CSV directly via the non-ZIP fallback path."""
    csv_path = tmp_path / "absentee_2024.csv"
    panel_pq = tmp_path / "csv_panel.parquet"
    _write_sample_absentee_csv(csv_path, count=12)

    acc = nc_mod._MailArrivalAccumulator()
    pq_writer = pq.ParquetWriter(panel_pq, nc_mod.PRIVATE_NC_PANEL_SCHEMA)
    try:
        diag = nc_mod.stream_nc_absentee_source(
            csv_path,
            year=2024,
            election_date_iso="2024-11-05",
            source_dataset_id="nc_absentee_2024g",
            pepper=b"unit-test-pepper",
            hmac_fn=lambda state, raw_id, *, pepper: f"{state}:{raw_id}",
            age_band_fn=lambda age: "40-44" if age else "UNKNOWN",
            writer=pq_writer,
            accumulator=acc,
        )
    finally:
        pq_writer.close()

    assert diag["rows_written"] == 12
    assert diag["mail_rows"] == 12
    assert diag["skipped_zip_member_count"] == 0
    assert pq.read_table(panel_pq).num_rows == 12


@pytest.mark.parametrize(
    "unsafe_member",
    [
        "../escape.csv",
        "sub/../escape.csv",
        r"sub\..\escape.csv",
        "/abs/path.csv",
        r"\abs\path.csv",
        "C:/evil.csv",
        r"C:\evil.csv",
        "__MACOSX/../escape.csv",
        "nested/bad\x00name.csv",
    ],
)
def test_zip_filter_rejects_traversal_and_absolute_paths(unsafe_member: str) -> None:
    """Fail closed on parent traversal, absolute paths, drive prefixes, and NUL bytes."""
    from zip_filters import (
        is_ignored_zip_member,
        is_unsafe_zip_member,
        select_nc_zip_csv_members,
    )

    assert is_unsafe_zip_member(unsafe_member) is True
    assert is_ignored_zip_member(unsafe_member) is True
    with pytest.raises(ValueError, match="Unsafe ZIP member path"):
        select_nc_zip_csv_members(["absentee_2024.csv", unsafe_member])


@pytest.mark.parametrize("bad_entry", ["../escape.csv", "/abs/path.csv"])
def test_stream_nc_absentee_source_fails_closed_on_unsafe_zip_member(
    tmp_path: Path, bad_entry: str
) -> None:
    """End-to-end streaming refuses ZIP archives containing traversal or absolute entries."""
    zip_path = tmp_path / "unsafe.zip"
    panel_pq = tmp_path / "unsafe_panel.parquet"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(bad_entry, "county_desc,ncid\nALAMANCE,NC000001\n")

    acc = nc_mod._MailArrivalAccumulator()
    pq_writer = pq.ParquetWriter(panel_pq, nc_mod.PRIVATE_NC_PANEL_SCHEMA)
    try:
        with pytest.raises(ValueError, match="Unsafe ZIP member path"):
            nc_mod.stream_nc_absentee_source(
                zip_path,
                year=2024,
                election_date_iso="2024-11-05",
                source_dataset_id="nc_absentee_2024g",
                pepper=b"unit-test-pepper",
                hmac_fn=lambda state, raw_id, *, pepper: f"{state}:{raw_id}",
                age_band_fn=lambda age: "40-44" if age else "UNKNOWN",
                writer=pq_writer,
                accumulator=acc,
            )
    finally:
        pq_writer.close()
