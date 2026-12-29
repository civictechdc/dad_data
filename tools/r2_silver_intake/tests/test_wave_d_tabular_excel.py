"""Wave D parser regression tests using local delimited, workbook and Silver Parquet fixtures."""

from __future__ import annotations

import gzip
import io
from pathlib import Path
import shutil
import tarfile

import openpyxl
from openpyxl.cell.rich_text import CellRichText
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli._runner_common import read_delimited_text_checked
from r2_silver_intake.cli.normalize_r2_silver import run_tabular_cluster_family
from r2_silver_intake.excel_helpers import (
    _read_excel_openpyxl,
    read_excel_calamine,
    type_excel_columns,
)
from r2_silver_intake.intake.adapters.tabular import (
    _normalize_excel_sheet_with_stats,
    detect_excel_header_row,
    is_headerless_first_row,
    read_csv_bytes_strict,
    read_csv_text_strict,
    read_excel_workbook_with_receipts,
    split_arlo_sections,
    stream_tar_csv_bundle,
    unwrap_dataframe_formula_literals,
)
from r2_silver_intake.intake.adapters.tabular_header_guard import (
    _matches_data_signature,
    detect_headerless_layout,
    read_arlo_sections,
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
    normalized, _ = _normalize_excel_sheet_with_stats(fallback)
    for df in (tables["Data"], read_excel_calamine(path), normalized):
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
    df, stats = read_delimited_text_checked(raw.encode(), r2_key=key, return_stats=True)
    assert list(df) == names and df.iat[0, 0] == first
    assert stats["raw_rows"] == len(df) == 2 and stats["header_rows"] == 0


def _runner(text: str) -> tuple[pd.DataFrame, dict]:
    return read_delimited_text_checked(text.encode(), return_stats=True)


@pytest.mark.parametrize("read", [read_csv_text_strict, _runner])
@pytest.mark.parametrize("width,switch", [(4, False), (4, True), (6, False), (6, True), (8, True)])
def test_sorted_dimensions_are_never_repeated_keys(read, width: int, switch: bool) -> None:
    rows = []
    for i in range(26):
        county = "Baldwin" if switch and i >= 20 else "Autauga"
        if width == 4:
            row = ["AL", county, f"Precinct {i + 1}"]
        else:
            row = ["Alabama", county, "President", "Alice", "DEM"]
            if width == 8:
                row.extend(["General", "In person"])
        rows.append([*row, str(142 + i)])
    df, stats = read("".join(",".join(row) + "\n" for row in rows))
    assert list(df) == [f"col_{i}" for i in range(width)]
    assert df.values.tolist() == rows and stats["header_rows"] == 0


@pytest.mark.parametrize("read", [read_csv_text_strict, _runner])
@pytest.mark.parametrize(
    "header,body",
    [
        ("Precinct,1", "West,32\nEast,23"),
        ("Jurisdiction,State,District,15", "Adams,CO,West,14\nBaker,OR,East,38"),
        ("Town,Ward,1", "Albany,First,9\nHudson,South,5"),
        ("Jurisdiction,1,2024", "Adams,4,51\nBoone,8,12"),
        ("County,01,02,03", "Adams,4,9,14\nBoone,0,2,12"),
        ("PC01,Name", "PC02,Alice\nPC03,Bob"),
        ("PS001,Description", "PS002,East\nPS003,West"),
    ],
)
def test_numbered_labels_survive_matching_body_types(read, header: str, body: str) -> None:
    rows = [line.split(",") for line in body.splitlines()]
    labels = header.split(",")
    assert not is_headerless_first_row(labels, rows[0])
    assert not _matches_data_signature([labels, *rows])
    df, stats = read(f"{header}\n{body}\n")
    assert list(df) == labels and stats["header_rows"] == 1
    assert df.values.tolist() == rows


@pytest.mark.parametrize("read", [read_csv_text_strict, _runner])
def test_sparse_zones_require_nonempty_agreement(read) -> None:
    rows = [["NM201", "Northwest Plateau"], ["AZ204", "Plateau"], ["CO101", ""]]
    df, stats = read("".join("|".join(row) + "\n" for row in rows))
    assert list(df) == ["col_0", "col_1"] and df.values.tolist() == rows
    assert stats["header_rows"] == 0 and stats["raw_rows"] == 3
    assert detect_headerless_layout([rows[0], ["", "Plateau"], ["", "Hills"]]) is None
    assert detect_headerless_layout([*rows, ["Unknown", "Hills"]]) is None


@pytest.mark.parametrize("read", [read_csv_text_strict, _runner])
@pytest.mark.parametrize("banner", ["", "Report title\n", "Report title,,,,\n"])
def test_headerless_fallback_uses_complete_records_after_banners(read, banner: str) -> None:
    raw = banner + 'AL,Autauga,"Precinct 1\nAnnex",,142\nAL,Autauga,School,North,12\n'
    df, stats = read(raw)
    assert stats["banner_rows"] == int(bool(banner)) and stats["header_rows"] == 0
    assert df.values.tolist() == [
        ["AL", "Autauga", "Precinct 1\nAnnex", "", "142"],
        ["AL", "Autauga", "School", "North", "12"],
    ]


def test_probe_cannot_skip_sparse_record_in_favor_of_fuller_record() -> None:
    raw = "Report title\nAL,Autauga,,,142\nAL,Autauga,,North,12\n"
    df, stats = read_csv_text_strict(raw)
    assert stats["banner_rows"] == 1 and stats["header_rows"] == 0
    assert df.values.tolist() == [
        ["AL", "Autauga", "", "", "142"],
        ["AL", "Autauga", "", "North", "12"],
    ]


def test_formula_cleanup_and_runner_preserve_real_positional_headers() -> None:
    labels = [f"col_{i}" for i in range(8)]
    frame = pd.DataFrame([line.split(",") for line in _GHCN.splitlines()], columns=labels)
    pd.testing.assert_frame_equal(unwrap_dataframe_formula_literals(frame), frame)
    raw = (",".join(labels) + "\n" + _GHCN).encode()
    # This key explicitly declares a header in the checked-in intake overrides.
    df = read_delimited_text_checked(raw, r2_key="raw/arlo_results.csv")
    pd.testing.assert_frame_equal(df, frame)


@pytest.mark.parametrize(
    "banner,section,sep",
    [
        ("######## AUDIT SETTINGS", "AUDIT_SETTINGS", ","),
        ("########AUDIT SETTINGS########", "AUDIT_SETTINGS", ","),
        ("######## CONTESTS, ROUNDS ########", "CONTESTS_ROUNDS", ","),
        ("######## AUDIT SETTINGS ########", "AUDIT_SETTINGS", "\t"),
        ("######## AUDIT SETTINGS ########", "AUDIT_SETTINGS", "|"),
    ],
)
def test_arlo_banner_variants_and_actual_dialect(banner: str, section: str, sep: str) -> None:
    raw = f"{banner}\nField{sep}Value\nLimit{sep}5%\n#### ROUNDS ####\nRound{sep}Count\n1{sep}80\n"
    df, stats = read_csv_text_strict(raw)
    assert df["_section"].tolist() == [section, "ROUNDS"]
    assert df.at[0, "Value"] == "5%" and df.at[1, "Count"] == "80"
    assert stats["delimiter"] == sep and stats["banner_rows"] == 2


def test_section_reader_can_detect_a_missing_delimiter_hint() -> None:
    report = read_arlo_sections(
        "#### SETTINGS ####\nField\tValue\nLimit\t5%\n",
        read_section=read_csv_text_strict,
        r2_key="settings.tsv",
        delimiter=None,
        has_header=None,
        max_bad_rows=0,
    )
    assert report is not None
    frame, stats = report
    assert stats["delimiter"] == "\t" and frame["Value"].tolist() == ["5%"]


def test_hash_text_does_not_bypass_lossless_quote_recovery() -> None:
    raw = 'id,comment\n1,"ticket ####123"\n2,"fix \\"this\\" today"\n'
    df, stats = read_csv_text_strict(raw)
    assert stats["quote_recovery"] == "escapechar_backslash"
    assert stats["banner_rows"] == stats["bad_rows"] == 0
    assert df["comment"].tolist() == ["ticket ####123", 'fix "this" today']


@pytest.mark.parametrize("sep", [",", "\t", "|"])
def test_runner_ignores_quoted_banners_and_finds_real_ones_past_line_40(sep: str) -> None:
    notes = (
        f'id{sep}comment\n1{sep}"Suite ####4"\n2{sep}"line one\n#### COMMENT ####\nline three"\n'
    )
    assert split_arlo_sections(notes) == [("section_0", notes)]
    df, stats = _runner(notes)
    assert list(df) == ["id", "comment"] and stats["banner_rows"] == 0
    assert df["comment"].tolist() == ["Suite ####4", "line one\n#### COMMENT ####\nline three"]
    raw = notes + f"3{sep}ok\n" * 45 + f"####AUDIT SETTINGS####\nField{sep}Value\nLimit{sep}5%\n"
    sections, stats = _runner(raw)
    assert sections["_section_index"].tolist() == ["0"] * 47 + ["1"]
    assert sections.at[1, "comment"] == df.at[1, "comment"]
    assert sections.at[47, "Value"] == "5%"
    assert stats["header_rows"] == 2 and stats["banner_rows"] == 1


@pytest.mark.parametrize("extra", ["unexpected", '" "', "S"])
def test_runner_rejects_late_nonempty_trailer(extra: str) -> None:
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded|csv_bad_lines_blocked"):
        _runner("RaceID,Votes\n" + "01,2,\n" * 21 + f"02,3,{extra}\n")


def test_runner_trailer_threshold_counts_logical_records() -> None:
    header = "RaceID,Votes\n"
    extra = '"A\nB",2,\n'
    normal = "02,3\n"
    df, stats = _runner(header + extra * 9 + normal)
    assert list(df) == ["RaceID", "Votes"] and stats["raw_rows"] == 10
    assert df["RaceID"].tolist() == ["A\nB"] * 9 + ["02"]
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded|csv_bad_lines_blocked"):
        _runner(header + extra * 8 + normal * 2)


def test_runner_trailer_check_uses_validated_caller_header() -> None:
    raw = b"Election Summary,Official\nCounty,Office\nAdams,Mayor,\nBaker,Clerk,\n"
    df, stats = read_delimited_text_checked(raw, header_row_index=1, return_stats=True)
    assert stats["banner_rows"] == 1 and stats["has_trailing_comma"]
    assert df.to_dict("list") == {"County": ["Adams", "Baker"], "Office": ["Mayor", "Clerk"]}


def test_excel_census_and_eavs_labels_preserve_nullable_ids(tmp_path: Path) -> None:
    ids = [
        "FIPSCode",
        "fips_code",
        "county_fips_code",
        "state_fips_code",
        "jurisdiction_fips",
        "geoid20",
        "geoid10",
        "zip_code",
        "zipcode",
        "zcta5",
        "precinct_code",
        "precinct_id",
        "vtdst20",
        "tractce",
        "blockce",
        "county_code",
        "state_code",
        "district_code",
        "district_id",
        "Location - FIPS",
        "FIPS.1",
    ]
    measures = [
        "votes",
        "population_2020",
        "turnout_total",
        "registered_voters",
        "precincts_reporting",
        "tract_population",
        "block_count",
    ]
    rows = [
        [*ids, *measures],
        *[[v] * len(ids) + [i] * len(measures) for i, v in enumerate((1001, 1003, None))],
    ]
    path = _workbook(tmp_path / "codes.xlsx", {"Data": rows})
    tables, _ = read_excel_workbook_with_receipts(path)
    fallback = _read_excel_openpyxl(path, header=None, dtype=object)
    normalized, _ = _normalize_excel_sheet_with_stats(fallback)
    for df in (read_excel_calamine(path), tables["Data"], normalized):
        for key in ids:
            assert isinstance(df[key].dtype, pd.StringDtype), key
            assert df[key].str.lstrip("0").iloc[:2].tolist() == ["1001", "1003"]
            assert pd.isna(df.at[2, key])
        assert df.at[0, "Location - FIPS"] == df.at[0, "zip_code"] == "01001"
        assert all(pd.api.types.is_numeric_dtype(df[col]) for col in measures)
        assert df["votes"].tolist() == [0, 1, 2]


def test_duplicate_identifier_columns_are_typed_independently_on_a_copy() -> None:
    raw = pd.DataFrame(
        [[1001, "00222", 0], [None, 1003, 1]], columns=["FIPS", "FIPS", "votes"], dtype=object
    )
    before = raw.copy()
    typed = type_excel_columns(raw)
    pd.testing.assert_frame_equal(raw, before)
    assert typed.iloc[0].tolist() == ["01001", "00222", 0]
    assert pd.isna(typed.iat[1, 0]) and typed.iat[1, 1] == "01003"
    assert pd.api.types.is_numeric_dtype(typed["votes"])


def test_merged_header_leaf_and_duplicate_suffix_preserve_ids() -> None:
    raw = pd.DataFrame(
        [
            ["Location", None, "Results"],
            ["FIPS", "FIPS", "votes"],
            [1001, 1003, 0],
            [1005, None, 14],
        ],
        dtype=object,
    )
    typed, _ = _normalize_excel_sheet_with_stats(raw)
    assert list(typed) == ["Location - FIPS", "Location - FIPS.1", "Results - votes"]
    assert typed.iloc[0].tolist() == ["01001", "01003", 0]
    assert pd.isna(typed.iat[1, 1]) and typed.iat[1, 2] == 14


def test_openpyxl_literal_empty_string_matches_calamine_numeric_inference(tmp_path: Path) -> None:
    # A rich text cell stores an explicit empty string, unlike an omitted cell.
    rows = [["FIPS", "votes"], ["01001", 17], ["01003", CellRichText([""])]]
    path = _workbook(tmp_path / "empty.xlsx", {"Data": rows})
    fallback = type_excel_columns(_read_excel_openpyxl(path, dtype=object))
    assert pd.api.types.is_numeric_dtype(fallback["votes"]) and pd.isna(fallback.at[1, "votes"])
    pd.testing.assert_frame_equal(fallback, read_excel_calamine(path))


@pytest.mark.parametrize("title", [[], [["Report title", None, None]]])
@pytest.mark.parametrize("labels", [["County", "1", "2"], ["County", "Votes", "Votes"]])
def test_excel_year_like_counts_do_not_displace_earlier_headers(
    title: list, labels: list[str]
) -> None:
    body = [["Autauga", 1950, 2024], ["Baldwin", 18, 36]]
    raw = pd.DataFrame([*title, labels, *body], dtype=object)
    assert detect_excel_header_row(raw) == len(title)
    normalized, _ = _normalize_excel_sheet_with_stats(raw)
    assert normalized.values.tolist() == body


def test_overview_data_tabs_receive_structural_inspection(tmp_path: Path) -> None:
    rows = [["County", "Votes"], ["Autauga", 42], ["Baldwin", 23]]
    sheets = {
        "Data": rows,
        "Overview by County": rows,
        "Overview 2024": rows,
        "Overview notes": [["Read these instructions"]],
    }
    tables, receipt = read_excel_workbook_with_receipts(
        _workbook(tmp_path / "overview.xlsx", sheets)
    )
    assert list(tables) == ["Data", "Overview by County", "Overview 2024"]
    assert receipt["doc_sheets_skipped"] == ["Overview notes"]
    assert all(df["Votes"].tolist() == [42, 23] for df in tables.values())


@pytest.mark.parametrize(
    ("text", "first_val"),
    [
        ("Democratic,120,450,900\nRepublican,98,410,800\n", "Democratic"),
        ("Total,120,450,900\nAdams,60,200,400\n", "Total"),
        ("Democratic,450\nRepublican,410\n", "Democratic"),
        ("Democratic,0,0,0\nRepublican,1,2,3\n", "Democratic"),
        ("NM201|Total|42\nAZ204|West|18\n", "NM201"),
    ],
)
def test_numbered_header_never_eats_party_total_or_zone_data_rows(
    text: str, first_val: str
) -> None:
    df, _ = read_csv_text_strict(text)
    assert len(df) == 2
    assert df.iloc[0, 0] == first_val
    assert list(df.columns)[0] == "col_0"


def test_multiline_banner_above_headerless_data_preserves_first_data_row() -> None:
    text = (
        "Report Title,,,,\n"
        "Election Date,2024-11-05,,,\n"
        "AL,Autauga,Precinct 1,North,142\n"
        "AL,Autauga,Precinct 2,South,12\n"
    )
    df, stats = read_csv_text_strict(text)
    assert stats["banner_rows"] == 2
    assert len(df) == 2
    assert df.iloc[0].tolist() == ["AL", "Autauga", "Precinct 1", "North", "142"]
    assert list(df.columns) == ["col_0", "col_1", "col_2", "col_3", "col_4"]
