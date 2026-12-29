"""Wave D parser regression tests using local delimited, workbook and Silver Parquet fixtures."""

from __future__ import annotations

import gzip
import io
from pathlib import Path
import shutil
import tarfile

import openpyxl
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.normalize_r2_silver import run_tabular_cluster_family
from r2_silver_intake.excel_helpers import _read_excel_openpyxl, read_excel_calamine
from r2_silver_intake.intake.adapters.tabular import (
    _normalize_excel_sheet_df,
    is_headerless_first_row,
    read_csv_bytes_strict,
    read_csv_text_strict,
    read_excel_workbook_with_receipts,
    split_arlo_sections,
    stream_tar_csv_bundle,
)

_GHCN = "US1MNDK0233,20260101,PRCP,20,,,N,0700\nCA001234567,20260102,TMIN,-14,T,,7,\n"
_DAILY = ["station_id", "obs_date", "element", "value", "m_flag", "q_flag", "s_flag", "obs_time"]
_KEYS = (
    "AD,ED,County,EDAD Status,Event,Party/Independent Body,Office/Position Title,"
    "District Key,Vote For,Unit Name,Tally"
)
_EDLEVEL = (
    f'{_KEYS},37,067,New York,IN-PLAY,General,,Mayor,1,1,"A, B",12\n'
    f"{_KEYS},38,068,New York,IN-PLAY,General,,Mayor,1,1,Public Counter,19\n"
)


@pytest.mark.parametrize("has_header", [None, False])
def test_daily_schema_applies_before_promotion_even_with_override(has_header: bool | None) -> None:
    df, stats = read_csv_bytes_strict(gzip.compress(_GHCN.encode()), has_header=has_header)
    assert df.columns.tolist() == _DAILY
    assert df.values.tolist() == [line.split(",") for line in _GHCN.splitlines()]
    assert stats["header_rows"] == stats["bad_rows"] == 0
    assert stats["raw_rows"] == stats["silver_rows"] == 2
    assert not stats["has_header"]


def test_single_global_station_and_near_miss() -> None:
    line = "CA001234567,20240229,AWND,+25,,,7,0000\n"
    data, _ = read_csv_text_strict(line)
    assert data.columns.tolist() == _DAILY
    assert data["obs_time"].tolist() == ["0000"]
    assert is_headerless_first_row(line.replace("0000", "").strip().split(","))
    other, _ = read_csv_text_strict(line.replace("AWND", "OTHER") * 2)
    assert "station_id" not in other and len(other) == 2


@pytest.mark.parametrize(
    ("sep", "row0", "row1"),
    [
        (
            "|",
            "NM|201|ABQ|Northwest Plateau|NM201|McKinley|35031|M|NW|36.4270|108.4064",
            "NM|202|ABQ|Chuska Mountains|NM202|San Juan|35045|M|NW|36.20|-108.7",
        ),
        ("|", "NM201|Northwest Plateau", "AZ204|Plateau"),
        ("\t", "North\t01001", "South\t01003"),
        (",", "West,-36.1,108.7", "East,37.1,-108.6"),
        (",", "20260101,3,4", "20260102,0,-1"),
    ],
)
def test_headerless_records_keep_each_field(sep: str, row0: str, row1: str) -> None:
    df, stats = read_csv_text_strict(f"{row0}\n{row1}\n")
    assert list(df) == [f"col_{i}" for i in range(len(row0.split(sep)))]
    assert df.values.tolist() == [row0.split(sep), row1.split(sep)]
    assert stats["delimiter"] == sep and not stats["has_header"]


@pytest.mark.parametrize(
    ("header", "body"),
    [
        ("county_fips,state,turnout_2024,mail_ballots", "01001,AL,72,98\n01003,AL,65,19"),
        ("office,votes", "1,100"),
        ("County,State,2020,2024", "Autauga,AL,72,98"),
        ("NM201,Label", "East,North\nWest,South"),
    ],
)
def test_real_headers_stay_headers(header: str, body: str) -> None:
    df, stats = read_csv_text_strict(f"{header}\n{body}\n")
    assert list(df) == header.split(",")
    assert df.values.tolist() == [row.split(",") for row in body.splitlines()]
    assert stats["header_rows"] == 1


@pytest.mark.parametrize("has_header", [None, False])
def test_repeated_keys_keep_values_and_first_record(has_header: bool | None) -> None:
    df, stats = read_csv_text_strict(_EDLEVEL, has_header=has_header)
    assert list(df) == _KEYS.split(",")
    assert df[["AD", "ED", "Unit Name", "Tally"]].values.tolist() == [
        ["37", "067", "A, B", "12"],
        ["38", "068", "Public Counter", "19"],
    ]
    assert stats["header_rows"] == 0
    assert stats["raw_rows"] == stats["silver_rows"] == 2


def test_repeated_keys_require_both_stable_labels_and_varying_values() -> None:
    df, _ = read_csv_text_strict("AD,ED,37,067\nAD,ED,37,068\n")
    assert df.to_dict("list") == {"AD": ["37", "37"], "ED": ["067", "068"]}
    for second in ("AD,ED,37,067", "AD,Ward,37,068"):
        raw = f"AD,ED,37,067\n{second}\n"
        original, _ = read_csv_text_strict(raw)
        assert original.values.tolist() == [row.split(",") for row in raw.splitlines()]


def test_changed_key_beyond_sample_is_never_discarded() -> None:
    raw = _EDLEVEL * 11 + _EDLEVEL.replace("Unit Name", "Another Label")
    with pytest.raises(ValueError, match="repeated_key"):
        read_csv_text_strict(raw)


def test_trailing_comma_uses_ninety_percent_of_logical_nonempty_records() -> None:
    header = "RaceID,RaceName,CandidateVotes,Percent\n"
    extra = '001,"Senator,\nUnited States",42,51%,\n\n'
    normal = "002,Clerk,12,49%\n"
    df, stats = read_csv_text_strict(header + extra * 9 + normal)
    assert list(df) == header.strip().split(",")
    assert df.iloc[0].tolist() == ["001", "Senator,\nUnited States", "42", "51%"]
    assert df.iloc[-1].tolist() == ["002", "Clerk", "12", "49%"]
    assert len(df) == 10 and stats["has_trailing_comma"] and stats["bad_rows"] == 0
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(header + "001,Senator,42,51%,\n" * 8 + normal * 2)


@pytest.mark.parametrize("extra", ["unexpected", '" "'])
def test_ragged_nonempty_field_after_sample_is_rejected(extra: str) -> None:
    raw = "RaceID,Votes\n" + "01,2,\n" * 21 + f"02,3,{extra}\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded.*bad_rows=1"):
        read_csv_text_strict(raw)


def test_record_counts_and_late_footnote_across_batches() -> None:
    raw = "Code,Label\n" + "01,First\n" * 8192 + "\n02,Last,S\n"
    df, stats = read_csv_text_strict(raw)
    assert stats["raw_rows"] == stats["silver_rows"] == len(df) == 8193
    assert stats["blank_rows"] == 1 and stats["bad_rows"] == 0
    assert df.iloc[-2:].values.tolist() == [["01", "First", ""], ["02", "Last", "S"]]


def test_arlo_sections_conserve_all_rows_and_headers() -> None:
    raw = (
        "######## AUDIT SETTINGS ########\nField,Value\nRisk Limit,5%\n\n"
        "######## CONTESTS ########\nContest,County,Votes\n"
        + "".join(f"Mayor,County {i},{i},\n" for i in range(45))
        + "######## ROUNDS ########\nRound,Complete\n1,Yes\n"
    )
    df, stats = read_csv_text_strict(raw)
    assert df["_section"].tolist() == ["AUDIT_SETTINGS", *(["CONTESTS"] * 45), "ROUNDS"]
    assert df["Value"].dropna().tolist() == ["5%"]
    assert df["Votes"].dropna().tolist() == [str(i) for i in range(45)]
    assert df.iloc[-1]["Complete"] == "Yes"
    assert stats["header_rows"] == stats["banner_rows"] == 3
    assert stats["blank_rows"] == 1 and stats["bad_rows"] == 0
    assert stats["silver_rows"] == stats["raw_rows"] == 47
    assert stats["has_trailing_comma"]


def test_arlo_shares_one_bad_row_budget_and_refuses_partial_success() -> None:
    raw = "#### A ####\nX,Y\n1,2\n3,4,5\n#### B ####\nX,Y\n6,7\n8,9,10\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(raw, max_bad_rows=1)
    df, stats = read_csv_text_strict(raw, max_bad_rows=2)
    assert stats["bad_rows"] == 2 and stats["raw_rows"] == 4
    assert df["X"].tolist() == ["1", "6"]


def test_section_markers_must_be_standalone_unquoted_records() -> None:
    raw = 'id,comment\n1,"Suite #4"\n2,"line one\n#### COMMENT ####\nline three"\n'
    assert [name for name, _ in split_arlo_sections(raw)] == ["section_0"]
    df, stats = read_csv_text_strict(raw)
    assert list(df) == ["id", "comment"] and stats["banner_rows"] == 0
    assert df["comment"].tolist() == ["Suite #4", "line one\n#### COMMENT ####\nline three"]


def test_tar_sections_use_real_markers_even_beyond_the_probe(tmp_path: Path) -> None:
    archive = tmp_path / "sections.tar"
    comment = b'id,comment\n1,"first\n#### QUOTED ####\nlast"\n'
    report = b"Name,Votes\n" + b"Town,42\n" * 9000 + b"#### ROUNDS ####\nRound,Complete\n1,Yes\n"
    with tarfile.open(archive, "w") as bundle:
        for name, source in (("notes.csv", comment), ("report.csv", report)):
            member = tarfile.TarInfo(name)
            member.size = len(source)
            bundle.addfile(member, io.BytesIO(source))
    df, skipped = stream_tar_csv_bundle(archive, source_r2_key="raw/sections.tar")
    assert not skipped
    assert df["_source_member"].value_counts().to_dict() == {
        "notes.csv": 1,
        "report.csv::section_0": 9000,
        "report.csv::ROUNDS": 1,
    }
    assert df.loc[0, "comment"] == "first\n#### QUOTED ####\nlast"
    assert df.iloc[-1]["Complete"] == "Yes"


def _workbook(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(path)
    book.close()
    return path


def test_excel_skips_named_documentation_only_alongside_data(tmp_path: Path) -> None:
    names = [
        "Documentation 2024",
        "CODEBOOK-v2",
        "Overview",
        "metadata_table",
        "Notes on counties",
        "ReadMe",
        "Definitions",
        "Contents",
        "Legend",
        "Methodology2024",
    ]
    doc = [["Field", "Type", "Index"], ["FIPS", "Text", 1]]
    data = [["County totals"], *([[]] * 12), ["FIPS", "County", "Votes"], ["01001", "Ada", 40]]
    path = _workbook(tmp_path / "county.xlsx", {**dict.fromkeys(names, doc), "Data": data})
    tables, receipt = read_excel_workbook_with_receipts(path)
    assert list(tables) == ["Data"]
    assert receipt["doc_sheets_skipped"] == names
    assert receipt["banner_rows"] == 13 and receipt["header_rows"] == 1
    assert tables["Data"].to_dict("list") == {"FIPS": ["01001"], "County": ["Ada"], "Votes": [40]}
    included, _ = read_excel_workbook_with_receipts(path, include_doc_sheets=True)
    assert list(included) == [*names, "Data"]


@pytest.mark.parametrize("other", [{}, {"Empty": []}])
def test_overview_without_another_data_sheet_is_kept(tmp_path: Path, other: dict) -> None:
    rows = [["Results"], [], ["FIPS", "2020", "2024"], ["01001", 8, 10]]
    path = _workbook(tmp_path / "only.xlsx", {"Overview": rows, **other})
    tables, receipt = read_excel_workbook_with_receipts(path)
    assert receipt["doc_sheets_skipped"] == [] and receipt["banner_rows"] == 2
    assert tables["Overview"].to_dict("list") == {"FIPS": ["01001"], "2020": [8], "2024": [10]}


def test_excel_ids_and_numeric_cells_survive_both_readers(tmp_path: Path) -> None:
    ids = [
        "FIPS",
        "county_fips",
        "State FIPS",
        "GEOID",
        "ZIP",
        "Zip5",
        "ZCTA",
        "Precinct",
        "precinct_id",
        "VTD",
        "Tract",
        "block",
        "district_id",
    ]
    measures = ["turnout_total", "population_2020", "votes"]
    rows = [
        [*ids, *measures],
        [*(["00123"] * len(ids)), 5, 312, 10],
        [1001, 1003, 1, 123, 2138, 2139, 2140, 7, 8, 9, 1, 2, 3, 6, 318, 0],
        [*([None] * len(ids)), None, 0, 11],
    ]
    path = _workbook(tmp_path / "ids.xlsx", {"Data": rows})
    tables, _ = read_excel_workbook_with_receipts(path)
    fallback = _read_excel_openpyxl(path, header=None, dtype=object)
    for df in (tables["Data"], read_excel_calamine(path), _normalize_excel_sheet_df(fallback)):
        assert df[ids].iloc[0].tolist() == ["00123"] * len(ids)
        assert df[ids].iloc[1].tolist() == [
            "01001",
            "01003",
            "01",
            "123",
            "02138",
            "02139",
            "02140",
            "7",
            "8",
            "9",
            "1",
            "2",
            "3",
        ]
        assert df[ids].iloc[2].isna().all()
        assert all(pd.api.types.is_numeric_dtype(df[col]) for col in measures)
        assert df.votes.tolist() == [10, 0, 11]


def test_excel_text_ids_are_never_reinterpreted_as_numbers_or_missing(tmp_path: Path) -> None:
    codes = ["1001", "001", "NA", "1001.0"]
    rows = [["FIPS", "Votes"], *[[code, n] for n, code in enumerate(codes)]]
    path = _workbook(tmp_path / "literal.xlsx", {"Counties": rows})
    tables, _ = read_excel_workbook_with_receipts(path)
    assert tables["Counties"]["FIPS"].tolist() == codes


def test_silver_excel_parquet_preserves_utf8_ids_and_numeric_metrics(tmp_path: Path) -> None:
    path = _workbook(
        tmp_path / "counties.xlsx",
        {
            "Notes - 2024": [["Field", "Type", "No"], ["FIPS", "Code", 1]],
            "Counties": [
                ["Totals by county"],
                [],
                ["FIPS", "ZIP", "Votes"],
                ["01001", "02138", 42],
            ],
        },
    )

    class LocalSource:
        def download_to_file(self, key: str, destination: Path) -> None:
            assert key == "raw/fixture/counties.xlsx"
            shutil.copyfile(path, destination)

    report = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/fixture/counties.xlsx",
                "source_group": "fixture",
                "header_sig": "ids",
                "stored_bytes": path.stat().st_size,
                "license_class": "open_academic_civic",
            }
        ],
        family="excel",
        client=LocalSource(),
        stage_dir=tmp_path,
        max_bytes=1_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert report["processed_files"] == 1
    result = pq.read_table(tmp_path / "silver/v1/excel/fixture__ids.parquet")
    assert result.num_rows == 1 and "type" not in result.column_names
    assert result["fips"].to_pylist() == ["01001"] and result["zip"].to_pylist() == ["02138"]
    assert pa.types.is_string(result.schema.field("fips").type)
    assert pa.types.is_integer(result.schema.field("votes").type)
    assert result["votes"].to_pylist() == [42]


@pytest.mark.parametrize(
    ("key", "raw", "names", "first"),
    [
        ("noaa/ghcn.csv", _GHCN, _DAILY, "US1MNDK0233"),
        ("nyc/EDLevel.csv", _EDLEVEL, _KEYS.split(","), "37"),
    ],
)
def test_runner_names_headerless_frames_before_silver(
    key: str, raw: str, names: list[str], first: str
) -> None:
    from r2_silver_intake.cli._runner_common import read_delimited_text_checked

    df, stats = read_delimited_text_checked(raw.encode(), r2_key=key, return_stats=True)
    assert list(df) == names and df.iat[0, 0] == first
    assert stats["raw_rows"] == len(df) == 2 and stats["header_rows"] == 0
