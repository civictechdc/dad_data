"""Exercise NC outcome accounting and ZIP custody with synthetic local files."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pandas as pd
import pyarrow.parquet as pq
import pytest

import reingest_nc_mail_dates as nc


def _counts(statuses: list[str]) -> nc._MailArrivalAccumulator:
    acc = nc._MailArrivalAccumulator()
    for status in statuses:
        acc.add_mail_record(
            year=2024,
            election_date_iso="2024-11-05",
            county_fips="37001",
            county_name="ALAMANCE",
            mail_channel="domestic_mail",
            race="UNDESIGNATED",
            ethnicity="UNDESIGNATED",
            ballot_send_dt="2024-10-01",
            ballot_rtn_dt="2024-10-15",
            outcome=nc.classify_nc_ballot_outcome(status),
            eday=date(2024, 11, 5),
        )
    return acc


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("WITNESS INFO INCOMPLETE", "rej_envelope_objective"),
        ("ASSISTANT INFO INCOMPLETE", "rej_envelope_objective"),
        ("NO WITNESS INFO", "rej_envelope_objective"),
        ("NOT PROPERLY NOTARIZED", "rej_envelope_objective"),
        ("SIGNATURE DIFFERENT", "rej_signature_mismatch"),
        ("VOTER SIGNATURE MISSING", "rej_signature_missing"),
        ("RETURNED - SIGNATURE MISMATCH", "rej_signature_mismatch"),
        ("PHOTO ID MISSING", "rej_envelope_objective"),
        ("NO PHOTO ID", "rej_envelope_objective"),
        ("ID EXCEPTION NOT ACCEPTED", "rej_envelope_objective"),
        ("RETURNED - NOT ACCEPTED", "rej_other_admin"),
        ("E-TRANSMISSION FAILURE", "rej_envelope_objective"),
        ("CONFLICT", "rej_envelope_objective"),
        ("WRONG VOTER", "rej_envelope_objective"),
        ("ENVELOPE NOT SEALED", "rej_envelope_objective"),
        ("NONCOMPLIANT", "rej_envelope_objective"),
    ],
)
def test_certified_nc_defect_counts_as_one_rejection(status: str, reason: str):
    assert nc.classify_nc_ballot_outcome(status) == reason
    acc = _counts([status, "PENDING CURE", "ACCEPTED - CURED"])
    row = acc.build_county_dataframe().iloc[0]
    assert row.ballots_rejected_total == 1 and row[reason] == 1
    assert row.ballots_accepted == 1 and row.ballots_cured == 1
    race = next(iter(acc.race_counts.values()))
    assert race["rejected_total"] == 1 and race["other_unresolved"] == 1


def test_unresolved_returns_are_never_rejections() -> None:
    unresolved = [
        "PENDING",
        "UNDER REVIEW",
        "CURABLE",
        "AWAITING",
        "PENDING CURE",
        "AWAITING WITNESS INFO",
        "PENDING - SIGNATURE DIFFERENT",
        "SIGNATURE MISMATCH UNDER REVIEW",
        "PHOTO ID MISSING - CURABLE",
        "WITNESS INFO REQUESTED",
        "APPLICATION REJECTED - SIGNATURE DIFFERENT",
        "NOT REJECTED - ENVELOPE NOT SEALED",
        "RETURNED - CURABLE",
        "CURABLE - MISSING SIGNATURE",
        "PENDING - LATE",
        "WITNESS UNDER REVIEW",
        "REJECTED - PENDING CURE",
        "RECEIVED",
        "UNKNOWN",
        "UNLISTED",
        "APPLICATION REJECTED",
        "NOT REJECTED",
        "INCOMPLETE",
        "UNRELATED",
    ]
    for status in unresolved:
        assert nc.classify_nc_ballot_outcome(status) == "other_unresolved", status
    acc = _counts(
        unresolved
        + [
            "ACCEPTED",
            "ACCEPTED - CURED",
            "COUNTED",
            "NOT CURED",
            "REJECTED",
            "RECEIVED AFTER DEADLINE",
        ]
    )
    row = acc.build_county_dataframe().iloc[0]
    assert row.ballots_rejected_total == 3
    assert row.rej_postal_late == 1
    assert row.ballots_accepted == 3 and row.ballots_cured == 1
    assert row.ballots_flagged_defect == 4
    race = next(iter(acc.race_counts.values()))
    assert race["rejected_total"] == 3 and race["accepted"] == 3
    assert race["other_unresolved"] == len(unresolved)


def test_one_open_return_cannot_be_recovered_by_subtraction() -> None:
    acc = _counts(["ACCEPTED"] * 22 + ["REJECTED"] * 11 + ["PENDING CURE"])
    row = acc.build_county_dataframe().iloc[0]
    assert (row.ballots_returned, row.ballots_accepted, row.ballots_rejected_total) == (34, 22, 11)
    race = acc.build_county_race_k11_dataframe().iloc[0]
    assert pd.isna(race.ballots_accepted) and pd.isna(race.ballots_rejected_total)


@pytest.fixture
def panel():
    return SimpleNamespace(
        ALLOWED_PANEL_COLUMNS=frozenset(nc.PRIVATE_NC_PANEL_SCHEMA.names),
        load_pepper=lambda **kw: b"synthetic",
        hmac_voter_id=lambda *args, **kw: "synthetic",
        age_to_5yr_band=lambda age: "UNKNOWN",
    )


def test_duplicate_local_source_id_stops_before_reading_second_file(tmp_path: Path, panel):
    local = tmp_path / "local.csv"
    local.write_text(
        "county_desc,ncid,ballot_rtn_status\nALAMANCE,fixture,COUNTED\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unique source identifier"):
        nc.run_reingest_nc_mail_dates(
            panel_dir=tmp_path,
            out_dir=tmp_path / "out",
            sources=[
                (2022, "2022-11-08", "same", "https://example.org/1"),
                (2024, "2024-11-05", "same", "https://example.org/2"),
            ],
            local_files={2022: local, 2024: tmp_path / "should-not-open.csv"},
            load_panel=lambda path: panel,
        )
    assert local.exists()
    assert not list(tmp_path.glob("nc_reingest_secure_*"))


@pytest.mark.parametrize("linked", [False, True])
def test_downloads_survive_until_verified_swap(tmp_path: Path, linked: bool, panel) -> None:
    pd.DataFrame({"voter_hmac": ["synthetic" if linked else "different"]}).to_parquet(
        tmp_path / "nc_voter_roll_panel.parquet"
    )
    downloads = []

    def download(url: str, dest: Path) -> str:
        assert all(p.is_file() for p in downloads)
        with zipfile.ZipFile(dest, "w") as archive:
            archive.writestr(
                "mail.csv",
                "county_desc,ncid,ballot_rtn_status\n" + "ALAMANCE,fixture,ACCEPTED\n" * 22,
            )
        downloads.append(dest)
        return nc.file_sha256(dest)

    local = tmp_path / "local.zip"
    with zipfile.ZipFile(local, "w") as archive:
        archive.writestr(
            "mail.csv", "county_desc,ncid,ballot_rtn_status\nALAMANCE,fixture,COUNTED\n"
        )
    local_hash = nc.file_sha256(local)

    def run():
        return nc.run_reingest_nc_mail_dates(
            panel_dir=tmp_path,
            out_dir=tmp_path / "out",
            sources=[
                (2022, "2022-11-08", "local", "https://example.org/local.zip"),
                (2024, "2024-11-05", "first", "https://example.org/a.zip"),
                (2026, "2026-11-03", "last", "https://example.org/b.zip"),
            ],
            local_files={2022: local},
            download_zip=download,
            load_panel=lambda path: panel,
        )

    target = tmp_path / "nc_absentee_panel.parquet"
    if linked:
        report = run()
        assert pq.read_metadata(target).num_rows == 45
        assert report["shredded_raw_files"] == ["first.zip", "last.zip"]
        assert len(downloads) == 2 and not downloads[0].parent.exists()
    else:
        with pytest.raises(RuntimeError, match="linkage"):
            run()
        assert not target.exists()
        assert len(downloads) == 2 and all(zipfile.is_zipfile(p) for p in downloads)
        assert downloads[0].parent.stat().st_mode & 0o777 == 0o700
        assert not list((tmp_path / "out").iterdir())
    assert nc.file_sha256(local) == local_hash
    assert not list(tmp_path.rglob("*.candidate.parquet"))


@pytest.mark.parametrize("statuses", [["ACCEPTED"] * 10, ["ACCEPTED"] * 22 + ["ACCEPTED - CURED"]])
def test_single_hidden_race_loses_both_labels(statuses: list[str]) -> None:
    rows = _counts(statuses).build_county_race_k11_dataframe()
    assert len(rows) == 1
    row = rows.iloc[0]
    assert row.k_suppressed and row.race == row.ethnicity == "ALL_SUPPRESSED"
    assert rows.filter(regex="^(ballots_|rej_|share_)|_rate$").isna().all().all()


@pytest.mark.parametrize(
    "failure", ["county_write", "race_contract", "county_verify", "race_verify", None]
)
def test_download_survives_until_both_outputs_verify(tmp_path: Path, panel, failure: str | None):
    pd.DataFrame({"voter_hmac": ["synthetic"]}).to_parquet(tmp_path / "nc_voter_roll_panel.parquet")
    out = tmp_path / "out"
    county = "nc_mail_arrival_county_agg"
    race = "nc_mail_arrival_county_race_k11"
    if failure == "county_write":
        (out / f"{county}.parquet").mkdir(parents=True)
    if failure == "race_contract":
        (out / f"{race}.odcs.json").mkdir(parents=True)
    downloads = []
    verified = []

    def download(url: str, dest: Path) -> str:
        with zipfile.ZipFile(dest, "w") as archive:
            archive.writestr(
                "mail.csv", "county_desc,ncid,ballot_rtn_status\nALAMANCE,fixture,ACCEPTED\n"
            )
        downloads.append(dest)
        return nc.file_sha256(dest)

    def verify(path: Path) -> dict:
        assert zipfile.is_zipfile(downloads[0])
        assert path.with_suffix(".odcs.json").is_file()
        if (failure, path.stem) in {("county_verify", county), ("race_verify", race)}:
            with path.open("ab") as stream:
                stream.write(b"corrupt")
        receipt = nc.verify_parquet_receipt(path)
        verified.append(path.stem)
        return receipt

    def run():
        return nc.run_reingest_nc_mail_dates(
            panel_dir=tmp_path,
            out_dir=out,
            sources=[(2024, "2024-11-05", "fixture", "https://example.org/mail.zip")],
            download_zip=download,
            load_panel=lambda path: panel,
            verify_receipt=verify,
        )

    if failure is None:
        assert run()["shredded_raw_files"] == ["fixture.zip"]
        assert verified == [county, race]
        assert not downloads[0].parent.exists()
    else:
        error = (
            pytest.raises(OSError)
            if failure in {"county_write", "race_contract"}
            else pytest.raises(ValueError, match="SHA-256 mismatch")
        )
        with error:
            run()
        assert verified == ([county] if failure.startswith("race") else [])
        assert zipfile.is_zipfile(downloads[0])
        assert downloads[0].parent.stat().st_mode & 0o777 == 0o700
        assert not (out / "nc_reingest_summary.json").exists()
