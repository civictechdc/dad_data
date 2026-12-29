"""Unit tests for tools/survey_error_evidence/evidence.py (B-04 & N-08)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

import evidence
import numpy as np
import openpyxl
import pandas as pd
import pytest


def test_filed_masks_all_negative_eac_sentinels() -> None:
    s = pd.Series([-66, -77, -88, -99, -888888, -999999, 0, 42, "100", "NA", None])
    out = evidence.filed(s)
    assert out.iloc[:6].isna().all()
    assert out.iloc[6] == 0.0
    assert out.iloc[7] == 42.0
    assert out.iloc[8] == 100.0
    assert out.iloc[9:].isna().all()


def test_by_code_normalizes_and_fails_closed_on_duplicates() -> None:
    df = pd.DataFrame(
        {
            "FIPSCode": ["100100000", "4820100000.0", "0900104720"],
            "val": [1, 2, 3],
        }
    )
    indexed = evidence.by_code(df)
    assert list(indexed.index) == ["0100100000", "4820100000", "0900104720"]

    dup_df = pd.DataFrame(
        {
            "FIPSCode": ["0100100000", "100100000.0", "4820100000"],
            "val": [1, 2, 3],
        }
    )
    with pytest.raises(ValueError, match="Duplicate FIPSCode"):
        evidence.by_code(dup_df)


def test_normalize_2006_id_handles_5_and_10_digit_codes() -> None:
    ids = pd.Series(["1001", "48201", "48201.0", "900104720", "0900104720", "5507953000"])
    out = evidence.normalize_2006_id(ids)
    assert list(out) == [
        "0100100000",
        "4820100000",
        "4820100000",
        "0900104720",
        "0900104720",
        "5507953000",
    ]

    with pytest.raises(ValueError, match="Invalid 2006 EAVS ID"):
        evidence.normalize_2006_id(pd.Series(["12345678901"]))

    with pytest.raises(ValueError, match="Invalid 2006 EAVS ID"):
        evidence.normalize_2006_id(pd.Series(["ABC12"]))


def test_zeros_2006_preserves_10_digit_mcd_ids_and_masks_sentinels() -> None:
    # Build 2006 joined and raw sheets mixing 5-digit county and 10-digit MCD IDs.
    joined = evidence.by_code(
        pd.DataFrame(
            {
                "FIPSCode": ["4820100000", "0900104720", "0603700000", "5507953000"],
                "State_Abbr": ["TX", "CT", "CA", "WI"],
                "Jurisdiction_Name": ["Harris", "Bridgeport", "Los Angeles", "Milwaukee"],
                "turnout_tot": [1000, 500, 2000, 1500],
                "extra_pad": [1, 2, 3, 4],
                "pollplace_tot": [0, 25, -99, 40],
                "pworker_tot": [100, 200, 300, 400],
            }
        )
    )
    sheet_a = pd.DataFrame(
        {
            "id": ["48201", "0900104720", "6037", "5507953000"],
            "state": ["TX", "CT", "CA", "WI"],
            "county": ["Harris", "Fairfield", "LA", "Milwaukee"],
            "place": ["", "Bridgeport", "", "Milwaukee"],
            "q_poll": ["None", "25", "0", "40"],
            "q_pw": ["100", "200", "300", "400"],
        }
    )
    empty_sheet = pd.DataFrame(
        {
            "id": ["48201", "0900104720", "6037", "5507953000"],
            "state": ["TX", "CT", "CA", "WI"],
            "county": ["Harris", "Fairfield", "LA", "Milwaukee"],
            "place": ["", "Bridgeport", "", "Milwaukee"],
        }
    )
    book = {
        "juri_02_34": sheet_a,
        "juri_set3a": empty_sheet,
        "juri_set3c": empty_sheet,
    }
    questions, examples = evidence.zeros_2006(joined, book, min_offices=2)
    assert len(questions) == 1
    row = questions.iloc[0]
    assert row["Joined file column"] == "pollplace_tot"
    assert row["2006 file column"] == "q_poll"
    assert row['"None" in 2006, 0 in joined file'] == 1
    # -99 in joined is masked by filed() to NaN, matching "0" in 2006 -> blank in joined.
    assert row["0 in 2006, blank in joined file"] == 1
    # Examples include Harris (4820100000) and Los Angeles (0603700000)
    assert set(examples["FIPS"]) == {"4820100000", "0603700000"}


def test_vermont_masks_negative_sentinels(tmp_path: Path) -> None:
    moved_csv = tmp_path / "moved_rows.csv"
    moved_csv.write_text(
        "eavs_row_id,numbers_are_on,columns\n"
        "2024|VT|5000700001|BURLINGTON,2024|VT|5000700002|SOUTH BURLINGTO,*\n",
        encoding="utf-8",
    )
    years = {
        2006: evidence.by_code(pd.DataFrame({"FIPSCode": ["5000700001"], "regist_tot": [100]})),
        2020: evidence.by_code(pd.DataFrame({"FIPSCode": ["5000700001"], "regist_tot": [-99]})),
        2022: evidence.by_code(pd.DataFrame({"FIPSCode": ["5000700001"], "regist_tot": [-888888]})),
        2024: evidence.by_code(pd.DataFrame({"FIPSCode": ["5000700001"], "regist_tot": [25000]})),
    }
    out = evidence.vermont(years, moved_csv)
    assert len(out) == 1
    assert pd.isna(out.loc[0, "2020"])
    assert pd.isna(out.loc[0, "2022"])
    assert out.loc[0, "2024"] == 25000.0
    assert out.loc[0, "Row that holds its 2024 numbers"] == "SOUTH BURLINGTON"


def test_booths_masks_negative_sentinels_before_addition(tmp_path: Path) -> None:
    # Regression test: scanners=-99, booth=100, total=1 MUST NOT match total == scanners + booth!
    for year, rel_file in evidence.BOOTHS_FILES.items():
        path = tmp_path / rel_file
        path.parent.mkdir(parents=True, exist_ok=True)
        c_scan, c_booth = (
            ("F7d_NumCounters", "F7d_NumBooths")
            if year == 2016
            else ("QF7d_Num_Counters", "QF7d_Num_Booths")
        )
        # Write valid .xlsx for every year (calamine reads zip-based xlsx regardless of suffix)
        df = pd.DataFrame(
            {
                "FIPSCode": ["0100100000", "0100300000", "0100500000"],
                c_scan: [-99, 10, -88],
                c_booth: [100, 50, -99],
            }
        )
        df.to_excel(path, index=False, engine="openpyxl")

    years = {
        year: evidence.by_code(
            pd.DataFrame(
                {
                    "FIPSCode": ["0100100000", "0100300000", "0100500000"],
                    "State_Abbr": ["AL", "AL", "AL"],
                    "Jurisdiction_Name": ["SentinelSumTrap", "RealBoothAdded", "NegativeBooth"],
                    # 01001 has -99 + 100 = 1 if unmasked! 01003 has 10 + 50 = 60 (real match).
                    "scanner_count1": [1, 60, -99],
                }
            )
        )
        for year in evidence.BOOTHS_FILES
    }
    out = evidence.booths(years, tmp_path)
    assert list(out["FIPS"].unique()) == ["0100300000"]
    assert len(out) == 4


def test_machines_2012_excludes_nan_and_sentinels_from_15x_errors_and_handles_missing_pk_id() -> (
    None
):
    # State XX has 3 rows: 2 with valid PK_ID swapped (row 0 has sentinel -99, row 1 has 50),
    # plus 1 row with non-numeric/missing PK_ID that must NOT raise IntCastingNaNError.
    section_f = pd.DataFrame(
        {
            "FIPSCode": ["9900100000", "9900200000", "9900300000"],
            "State": ["XX", "XX", "XX"],
            "Jurisdiction": ["Beta County", "Alpha County", "BadPK County"],
            "PK_ID": [2, 1, "not_a_number"],
            # Row 0 (FIPS 99001, usual=50) published=-99 (sentinel->NaN), matched=50 (from row 1).
            # Row 1 (FIPS 99002, usual=500) published=50 (10x off!), matched=-99 (sentinel->NaN).
            "QF7a_Num": [-99, 50, 10],
            "QF7b_Num": [-88, -88, -88],
            "QF7c_Num": [np.nan, np.nan, np.nan],
        }
    )
    years = {
        2010: evidence.by_code(
            pd.DataFrame(
                {
                    "FIPSCode": ["9900100000", "9900200000", "9900300000"],
                    "drenovvpat_count1": [50, 500, 10],
                    "drevvpat_count1": [0, 0, 0],
                    "bmd_count1": [0, 0, 0],
                }
            )
        ),
        2014: evidence.by_code(
            pd.DataFrame(
                {
                    "FIPSCode": ["9900100000", "9900200000", "9900300000"],
                    "drenovvpat_count1": [50, 500, 10],
                    "drevvpat_count1": [0, 0, 0],
                    "bmd_count1": [0, 0, 0],
                }
            )
        ),
    }

    states, offices = evidence.machines_2012(years, section_f)
    assert len(states) == 1
    st_row = states.iloc[0]
    assert st_row["State"] == "XX"
    assert st_row["Counts that can be tested"] == 2
    # Row 0 published is NaN (NOT counted as 1.5x off); Row 1 published is 50 vs usual 500 (1.5x off).
    assert st_row["1.5x off 2010 and 2014, as published"] == 1
    assert st_row["Missing in 2012, as published"] == 1
    # Row 0 matched is 50 vs usual 50 (not off); Row 1 matched is NaN (NOT counted as 1.5x off).
    assert st_row["1.5x off after matching by PK_ID order"] == 0
    assert st_row["Missing after matching by PK_ID order"] == 1
    assert st_row["Better after"] == "yes"
    # Verify negative sentinel -99 stays NaN in office output, never 0 or -99.
    assert offices["2012 as published"].isna().sum() == 1
    assert offices["2012 after matching by PK_ID order"].isna().sum() == 1


def test_find_eavs_dta_returns_sorted_deterministic_match(tmp_path: Path) -> None:
    year_dir = tmp_path / "2024"
    year_dir.mkdir()
    (year_dir / "z_EAVS_2024.dta").write_bytes(b"z")
    (year_dir / "a_EAVS_2024.dta").write_bytes(b"a")
    assert evidence.find_eavs_dta(year_dir).name == "a_EAVS_2024.dta"

    empty_dir = tmp_path / "2020"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError, match="No \\*EAVS\\*\\.dta"):
        evidence.find_eavs_dta(empty_dir)


def test_readme_records_dynamic_date_and_input_sha256_and_writes_xlsx(tmp_path: Path) -> None:
    sample_a = tmp_path / "sample_a.bin"
    sample_a.write_bytes(b"hello eavs evidence")
    expected_sha = hashlib.sha256(b"hello eavs evidence").hexdigest()

    readme_df = evidence.build_readme_notes({"timeseries": sample_a}, run_date="2026-12-27")
    items = dict(zip(readme_df["Item"], readme_df["Note"], strict=True))
    assert items["Run date (UTC)"] == "2026-12-27"
    assert expected_sha in items["Input SHA-256 (timeseries)"]
    assert "December 26, 2026" not in items["What this is"]
    assert "129,803" in items["2006 Report Table B reference figures"]

    out_xlsx = tmp_path / "evidence_out.xlsx"
    evidence.write(out_xlsx, {"Read me": readme_df})
    wb = openpyxl.load_workbook(out_xlsx)
    assert wb.sheetnames == ["Read me"]
    ws = wb["Read me"]
    values = [row for row in ws.iter_rows(min_row=2, values_only=True)]
    assert ("Run date (UTC)", "2026-12-27") in values


def test_vendored_moved_rows_integrity_and_schema() -> None:
    path = evidence.DEFAULT_MOVED_ROWS
    assert path.exists()
    assert path.name == "survey_moved_rows.csv"
    raw = path.read_bytes()
    assert len(raw) == 503524
    assert (
        hashlib.sha256(raw).hexdigest()
        == "2b8a8c5633d2270d72d37e06deae1f0a9fad692c9d6b9133aaa332edbe354a7d"
    )
    assert len(raw.splitlines()) == 3813

    df = evidence.validate_moved_rows_csv(path)
    assert list(df.columns) == ["eavs_row_id", "numbers_are_on", "columns"]
    assert len(df) == 3812
    assert (df["columns"].str.strip() == "").sum() == 0
    assert (df["eavs_row_id"] == "").sum() == 7
    assert (df["numbers_are_on"] == "").sum() == 38

    five_part_re = re.compile(r"\A\d{4}\|[A-Z]{2}\|[^|\r\n]+\|[^|\r\n]+\|[^|\r\n]+\Z")
    for col in ("eavs_row_id", "numbers_are_on"):
        non_empty = df.loc[df[col] != "", col]
        assert non_empty.str.match(five_part_re).all()
        assert all(all(part.strip() for part in key.split("|")[2:]) for key in non_empty)

    vt = evidence.moved_rows(path, "2024", "VT")
    ks = evidence.moved_rows(path, "2020", "KS")
    assert len(vt) == 17
    assert len(ks) == 105
    assert (vt["FIPS"].str.len() > 0).all()
    assert (ks["FIPS"].str.len() > 0).all()


def test_moved_rows_handles_all_blank_source_or_target(tmp_path: Path) -> None:
    only_row_id = tmp_path / "only_row_id.csv"
    only_row_id.write_text(
        "eavs_row_id,numbers_are_on,columns\n2024|VT|5000700001|BURLINGTON|1,,regist_tot\n",
        encoding="utf-8",
    )
    out = evidence.moved_rows(only_row_id, "2024", "VT")
    assert len(out) == 1
    assert out.iloc[0]["FIPS"] == "5000700001"
    assert out.iloc[0]["source"] == ""
    assert out.iloc[0]["row"] == ""

    only_source = tmp_path / "only_source.csv"
    only_source.write_text(
        "eavs_row_id,numbers_are_on,columns\n,2024|VT|5000700002|SOUTH BURLINGTON|1,regist_tot\n",
        encoding="utf-8",
    )
    out_all = evidence.moved_rows(only_source)
    assert len(out_all) == 1
    assert out_all.iloc[0]["FIPS"] == ""
    assert out_all.iloc[0]["source"] == "5000700002"
    assert evidence.moved_rows(only_source, "2024", "VT").empty


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ("eavs_row_id,numbers_are_on\n2024|VT|5000700001|BURLINGTON|1,\n", "expected columns"),
        (
            "numbers_are_on,eavs_row_id,columns\n,2024|VT|5000700001|BURLINGTON|1,*\n",
            "expected columns",
        ),
        ("eavs_row_id,numbers_are_on,columns,extra\na,b,c,d\n", "expected columns"),
        ("eavs_row_id,numbers_are_on,columns\n", "no data rows"),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VT|5000700001|BURLINGTON|1,2024|VT|5000700002|SOUTH BURLINGTON|1,   \n",
            "blank 'columns'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n,,regist_tot\n",
            "both 'eavs_row_id' and 'numbers_are_on'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\nnot-a-valid-id,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n20XX|VT|5000700001|BURLINGTON|1,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VERMONT|5000700001|BURLINGTON|1,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VT||BURLINGTON|1,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VT|5000700001,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VT|5000700001|BURLINGTON|1|extra,,regist_tot\n",
            "malformed 'eavs_row_id'",
        ),
        ("eavs_row_id,numbers_are_on,columns\n   ,,regist_tot\n", "malformed 'eavs_row_id'"),
        (
            "eavs_row_id,numbers_are_on,columns\n,bad-target,regist_tot\n",
            "malformed 'numbers_are_on'",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n,2024|vt|5000700002|SOUTH BURLINGTON|1,regist_tot\n",
            "malformed 'numbers_are_on'",
        ),
        ("", "file is empty"),
        (
            "eavs_row_id,numbers_are_on,columns\nJUNK_COL,2024|VT|5000700001|BURLINGTON|1,2024|VT|5000700002|SOUTH BURLINGTON|1,regist_tot\n",
            "expected 3 columns, got 4",
        ),
        (
            "eavs_row_id,numbers_are_on,columns\n2024|VT|5000700001|BURLINGTON|1,regist_tot\n",
            "expected 3 columns, got 2",
        ),
        (
            'eavs_row_id,numbers_are_on,columns\n"2024\n|VT|5000700001|BURLINGTON|1",,regist_tot\n',
            "malformed 'eavs_row_id'",
        ),
        (
            'eavs_row_id,numbers_are_on,columns\n"2024|VT\n|5000700001|BURLINGTON|1",,regist_tot\n',
            "malformed 'eavs_row_id'",
        ),
        (
            'eavs_row_id,numbers_are_on,columns\n"2024|VT|5000700001|BURLINGTON\n|1",,regist_tot\n',
            "malformed 'eavs_row_id'",
        ),
    ],
)
def test_validate_moved_rows_csv_rejects_malformed_inputs(
    tmp_path: Path, content: str, match: str
) -> None:
    bad_csv = tmp_path / "bad_moved_rows.csv"
    bad_csv.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        evidence.validate_moved_rows_csv(bad_csv)


def test_parse_args_defaults_and_overrides_moved_rows() -> None:
    default_args = evidence.parse_args(["ts.xlsx", "inputs", "out.xlsx"])
    assert default_args.timeseries == Path("ts.xlsx")
    assert default_args.inputs == Path("inputs")
    assert default_args.out == Path("out.xlsx")
    assert default_args.moved_rows == evidence.DEFAULT_MOVED_ROWS

    override_args = evidence.parse_args(
        ["ts.xlsx", "inputs", "out.xlsx", "--moved-rows", "custom.csv"]
    )
    assert override_args.moved_rows == Path("custom.csv")
