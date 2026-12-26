"""W5 FE-Tabular tests: banner/date-pivoted headers, spacer drops, RFC-4180 DuckDB, gap meta."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import _runner_common
from r2_silver_intake.cli._runner_common import (
    duckdb_stream_csv_to_parquet,
    extract_df_gap_meta,
    read_delimited_text_checked,
)
from r2_silver_intake.intake.adapters.tabular import (
    _is_banner_above_header_rows,
    drop_empty_placeholder_columns,
    strip_all_blank_csv_rows_and_banner,
)


def test_az07_banner_blanks_spacers_and_stale_header_row_index() -> None:
    """4-row banner + all-comma blank lines + 9 empty spacer cols never double-skip."""
    spacer_hdr = "," * 9
    spacer_row = "," * 9
    blank_line = "," * 13 + "\n"
    lines = [
        "Arizona Early Voting Summary" + "," * 13 + "\n",
        "General Election 2026" + "," * 13 + "\n",
        "Report Generated,11/02/2026" + "," * 12 + "\n",
        "Preliminary Totals" + "," * 13 + "\n",
        blank_line,
        blank_line,
        f"County,Precincts,Date/Period,Early Ballots,Total{spacer_hdr}\n",
        f"Maricopa,748,10/19/2026 - 10/31/2026,1250000,1250000{spacer_row}\n",
        blank_line,
        f"Pima,249,10/19/2026 - 10/31/2026,310000,310000{spacer_row}\n",
        f"Yavapai,55,10/19/2026 - 10/31/2026,95000,95000{spacer_row}\n",
    ]
    raw = "".join(lines).encode("utf-8")

    df, stats = read_delimited_text_checked(
        raw,
        delimiter=",",
        header_row_index=4,
        r2_key="raw/az/az07_early_voting.csv",
        return_stats=True,
    )
    assert list(df.columns) == [
        "County",
        "Precincts",
        "Date/Period",
        "Early Ballots",
        "Total",
    ]
    assert len(df) == 3
    assert df["County"].tolist() == ["Maricopa", "Pima", "Yavapai"]
    assert df["Early Ballots"].tolist() == ["1250000", "310000", "95000"]
    assert stats["banner_rows"] == 4
    assert stats["blank_rows"] == 3
    assert stats["header_rows"] == 1
    assert stats["bad_rows"] == 0


@pytest.mark.parametrize("pad_banner_commas", [True, False])
def test_ev_totals_multirow_banner_date_pivoted_headers_and_interior_blanks(
    pad_banner_commas: bool,
) -> None:
    """EV-Totals 2-row banner + date-pivoted headers + 10k+ interior blanks + trailing spacers."""
    dates = [f"10/{day}/2026" for day in range(19, 32)]
    header_cols = ["Jurisdiction", "Election Name", "Poll Place", *dates, "Total"]
    total_cols = len(header_cols) + 2  # 2 trailing empty spacer cols
    banner_pad = "," * (total_cols - 2) if pad_banner_commas else ""
    interior_blank = "," * (total_cols - 1) + "\n"

    parts = [
        f"Election Date,Report Date{banner_pad}\n",
        f"11/03/2026,11/2/2026{banner_pad}\n",
        ",".join(header_cols) + ",,\n",
    ]
    n_rows = 188
    blanks_inserted = 0
    for i in range(n_rows):
        counts = [str((i + d) % 17 + 1) for d in range(len(dates))]
        row_total = str(sum(int(c) for c in counts))
        parts.append(
            f"County_{i % 12:02d},General 2026,Site {i:03d},"
            + ",".join(counts)
            + f",{row_total},,\n"
        )
        # Insert 10,000+ interior blank lines spread across the file.
        if i == 0:
            parts.append(interior_blank * 5_000)
            blanks_inserted += 5_000
        elif i == 1:
            parts.append(interior_blank * 5_000)
            blanks_inserted += 5_000
        elif i < 100:
            parts.append(interior_blank * 5)
            blanks_inserted += 5

    raw = "".join(parts).encode("utf-8")
    assert blanks_inserted >= 10_000

    df, stats = read_delimited_text_checked(
        raw,
        delimiter=",",
        header_row_index=2,
        r2_key="raw/ev/EV-Totals-10-31-26.csv",
        return_stats=True,
    )
    assert list(df.columns) == header_cols
    assert len(df) == n_rows
    assert df.iloc[0]["Jurisdiction"] == "County_00"
    assert df.iloc[0]["Poll Place"] == "Site 000"
    assert df.iloc[-1]["Poll Place"] == f"Site {n_rows - 1:03d}"
    assert stats["banner_rows"] == 2
    assert stats["blank_rows"] == blanks_inserted
    assert stats["header_rows"] == 1
    assert stats["bad_rows"] == 0


def test_banner_stripper_sparse_header_and_date_row_negative_controls() -> None:
    """Negative controls keep valid sparse headers and reject date-over-date/data rows."""
    # h == 1 sparse semantic header stays intact.
    sparse_h1 = "County,Precinct,,\nAdams,P01,Democrat,Primary\nBaker,P02,Republican,Primary\n"
    cleaned, cstats = strip_all_blank_csv_rows_and_banner(sparse_h1, delimiter=",")
    assert cstats["banner_rows_stripped"] == 0
    assert cleaned == sparse_h1

    # h >= 2 with sparse semantic r0 above only a 3-col header (< 4 cols) stays protected.
    rows_3col = [
        ["County", "Precinct", "", ""],
        ["Summary", "10/31/2026", "", ""],
        ["Jurisdiction", "10/19/2026", "Total", ""],
        ["Adams", "10", "10", ""],
    ]
    assert _is_banner_above_header_rows(rows_3col, 2) is False

    # h >= 2 sparse semantic r0 + non-metadata r1 above non-semantic row stays protected.
    sparse_multi_csv = (
        "County,Precinct,,\nAdams,P01,,\nBaker,P02,Democrat,Primary\nClark,P03,Republican,2024\n"
    )
    cleaned_sm, cstats_sm = strip_all_blank_csv_rows_and_banner(sparse_multi_csv, delimiter=",")
    assert cstats_sm["banner_rows_stripped"] == 0
    assert cleaned_sm == sparse_multi_csv

    # Data row containing dates without >= 2 semantic header tokens in non_date_h is rejected.
    date_data_csv = "Report Title,,,\nAdams,P01,10/19/2026,100\nBaker,P02,10/20/2026,200\n"
    cleaned_dd, cstats_dd = strip_all_blank_csv_rows_and_banner(date_data_csv, delimiter=",")
    assert cstats_dd["banner_rows_stripped"] == 0
    assert cleaned_dd == date_data_csv

    # Date-over-date (10/19/2026 over 10/21/2026) never counts as type contrast.
    rows_date_over_date = [
        ["Election Date", "Report Date", "", ""],
        ["11/03/2026", "11/2/2026", "", ""],
        ["Jurisdiction", "Total", "10/19/2026", "10/20/2026"],
        ["Adams", "Alpha", "10/21/2026", "10/22/2026"],
    ]
    assert _is_banner_above_header_rows(rows_date_over_date, 2) is False

    # Date-pivoted candidate header with no numeric/date contrast in r_next is rejected.
    rows_no_contrast = [
        ["Election Date", "Report Date", "", "", ""],
        ["11/03/2026", "11/2/2026", "", "", ""],
        ["Jurisdiction", "Total", "10/19/2026", "10/20/2026", "Notes"],
        ["Adams", "Alpha", "Beta", "Gamma", "Delta"],
    ]
    assert _is_banner_above_header_rows(rows_no_contrast, 2) is False


def test_leading_blank_lines_adjust_caller_header_row_index() -> None:
    """Leading blank lines decrement caller header_row_index when no banner is stripped."""
    raw_no_banner = b"\n\nCounty,Office,Party\nAdams,Mayor,DEM\nBaker,Clerk,REP\nClark,Judge,IND\n"
    df_a, st_a = read_delimited_text_checked(
        raw_no_banner,
        delimiter=",",
        header_row_index=2,
        r2_key="raw/test/leading_blanks.csv",
        return_stats=True,
    )
    assert list(df_a.columns) == ["County", "Office", "Party"]
    assert df_a["County"].tolist() == ["Adams", "Baker", "Clark"]
    assert st_a["banner_rows"] == 0
    assert st_a["blank_rows"] == 2

    raw_with_banner = b"\n\nElection Summary,Official\nCounty,Office\nAdams,Mayor\nBaker,Clerk\n"
    df_b, st_b = read_delimited_text_checked(
        raw_with_banner,
        delimiter=",",
        header_row_index=3,
        r2_key="raw/test/leading_blanks_banner.csv",
        return_stats=True,
    )
    assert list(df_b.columns) == ["County", "Office"]
    assert df_b["County"].tolist() == ["Adams", "Baker"]
    assert st_b["banner_rows"] == 1
    assert st_b["blank_rows"] == 2


def test_post_strip_reprobe_blocks_shifted_cvr_header() -> None:
    """Blank rows pushing a Dominion 4-row CVR header past 32 KiB still get blocked."""
    padding_blanks = b",,,,,,,\n" * 5_000  # 40 KiB of all-comma blank lines
    cvr_block = (
        b"County General Election\n"
        b"President (Vote For=1),,,,\n"
        b"Cast Vote Record,Tabulator,Batch,Record Id,Precinct\n"
        b"1,10,1,100,P1\n"
    )
    with pytest.raises(ValueError, match="multirow_or_cvr_header"):
        read_delimited_text_checked(
            padding_blanks + cvr_block,
            r2_key="raw/test/shifted_cvr.csv",
        )


def test_fallback_strict_drops_empty_spacer_cols_with_unescaped_quotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When pandas falls back to read_csv_text_strict, blank-header spacer cols are dropped."""
    raw = b'County,Note,Votes,,\nAdams,"North "Annex" Hall",120,,\nBaker,City Hall,80,,\n'

    def _force_fallback(*args: object, **kwargs: object) -> tuple[pd.DataFrame, int]:
        raise ValueError("csv_bad_lines_blocked:forced")

    monkeypatch.setattr(_runner_common, "_read_csv_checked_once", _force_fallback)
    df, stats = read_delimited_text_checked(
        raw,
        delimiter=",",
        r2_key="raw/test/fallback_spacer.csv",
        return_stats=True,
    )
    assert list(df.columns) == ["County", "Note", "Votes"]
    assert len(df) == 2
    assert df["County"].tolist() == ["Adams", "Baker"]
    assert df["Votes"].tolist() == ["120", "80"]
    assert stats["bad_rows"] == 0


def test_drop_empty_placeholder_columns_behavior() -> None:
    """Drops only 100%-empty blank or ``Unnamed: N`` columns as an independent copy."""
    df = pd.DataFrame(
        [
            ["Adams", None, "  ", "", "x", "", "0"],
            ["Baker", "", pd.NA, "\t", "", None, "None"],
        ],
        columns=[
            "County",
            "",
            "Unnamed: 2",
            "unnamed: 3",
            "Unnamed: 4",
            "No Data",
            "Unnamed: 6",
        ],
    )
    df.attrs["source_gaps"] = ["sample_gap"]
    out = drop_empty_placeholder_columns(df)
    assert list(out.columns) == ["County", "Unnamed: 4", "No Data", "Unnamed: 6"]
    assert out.attrs["source_gaps"] == ["sample_gap"]
    out.iloc[0, 0] = "Changed"
    assert df.iloc[0, 0] == "Adams"

    # Duplicate placeholder column names handled positionally without raising.
    dup = pd.DataFrame([["Adams", "", "keep"], ["Baker", "   ", ""]], columns=["County", "", ""])
    dup_out = drop_empty_placeholder_columns(dup)
    assert list(dup_out.columns) == ["County", ""]
    assert dup_out.iloc[0, 1] == "keep"

    # Empty (0-row) frame is returned unchanged.
    empty = pd.DataFrame(columns=["County", "", "Unnamed: 2"])
    assert list(drop_empty_placeholder_columns(empty).columns) == ["County", "", "Unnamed: 2"]


def test_duckdb_stream_csv_rfc4180_quoting_and_fail_closed_ragged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rfc4180_quoting=True parses late RFC-4180 quotes strictly and still rejects ragged rows."""
    lines = ["county,note,votes\n"]
    lines.extend(f"County_{i % 10},Plain Polling Site {i},{i + 1}\n" for i in range(2_500))
    lines.append('Adams,"JOHN DOVE J.D."" PONE""",120\n')
    csv_bytes = "".join(lines).encode("utf-8")
    csv_path = tmp_path / "late_rfc4180.csv"
    csv_path.write_bytes(csv_bytes)
    sha = hashlib.sha256(csv_bytes).hexdigest()

    captured_sql: list[str] = []
    real_run = _runner_common.run_duckdb_json

    def _spy(sql: str, *args: object, **kwargs: object) -> list[dict[str, object]]:
        captured_sql.append(sql)
        return real_run(sql, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_runner_common, "run_duckdb_json", _spy)
    out_pq = tmp_path / "rfc4180.parquet"
    res = duckdb_stream_csv_to_parquet(
        csv_path,
        out_pq,
        source_r2_key="raw/test/late_rfc4180.csv",
        source_sha256=sha,
        rfc4180_quoting=True,
    )
    assert captured_sql
    assert "quote='\"'" in captured_sql[-1]
    assert "escape='\"'" in captured_sql[-1]
    assert "store_rejects=true" in captured_sql[-1]
    assert "strict_mode=false" not in captured_sql[-1]
    assert res.silver_rows == 2_501
    assert res.bad_rows == 0
    df = pq.read_table(out_pq).to_pandas()
    assert len(df) == 2_501
    assert df.iloc[2_500]["county"] == "Adams"
    assert df.iloc[2_500]["note"] == 'JOHN DOVE J.D." PONE"'
    assert df.iloc[2_500]["votes"] == "120"

    # Ragged rows MUST still fail closed under rfc4180_quoting=True.
    ragged_bytes = b"id,a,b\n1,ok,ok\n2,Broken,Only,Too,Many,Cols\n"
    ragged_path = tmp_path / "ragged.csv"
    ragged_path.write_bytes(ragged_bytes)
    with pytest.raises(ValueError, match=r"csv_rejects_exceeded:[1-9]\d*>0"):
        duckdb_stream_csv_to_parquet(
            ragged_path,
            tmp_path / "ragged.parquet",
            source_r2_key="raw/test/ragged.csv",
            source_sha256=hashlib.sha256(ragged_bytes).hexdigest(),
            rfc4180_quoting=True,
        )


def test_extract_df_gap_meta_dropped_empty_geometry() -> None:
    """Includes dropped_empty_null_geometry_features only when strictly positive non-bool."""
    assert extract_df_gap_meta(None) == {}

    df_zero = pd.DataFrame({"a": [1]})
    df_zero.attrs["dropped_empty_null_geometry_features"] = 0
    assert extract_df_gap_meta(df_zero) == {}

    df_bool = pd.DataFrame({"a": [1]})
    df_bool.attrs["dropped_empty_null_geometry_features"] = True
    assert extract_df_gap_meta(df_bool) == {}

    df_pos = pd.DataFrame({"a": [1]})
    df_pos.attrs["exceeded_transfer_limit"] = True
    df_pos.attrs["source_gaps"] = ["gap_a"]
    df_pos.attrs["dropped_empty_null_geometry_features"] = 7
    assert extract_df_gap_meta(df_pos) == {
        "exceeded_transfer_limit": True,
        "source_gaps": ["gap_a"],
        "dropped_empty_null_geometry_features": 7,
    }


def test_duckdb_stream_tsv_rfc4180_quoting_overrides_use_quote_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rfc4180_quoting=True disables use_quote_none even when sample TSV lines lack quotes."""
    lines = ["county\tnote\tvotes\n"]
    lines.extend(f"County_{i % 10}\tPlain Polling Site {i}\t{i + 1}\n" for i in range(25))
    lines.append('Adams\t"North\t""Annex"""\t120\n')
    tsv_bytes = "".join(lines).encode("utf-8")
    tsv_path = tmp_path / "late_rfc4180.tsv"
    tsv_path.write_bytes(tsv_bytes)
    sha = hashlib.sha256(tsv_bytes).hexdigest()

    captured_sql: list[str] = []
    real_run = _runner_common.run_duckdb_json

    def _spy_run(sql: str, *args: object, **kwargs: object) -> object:
        captured_sql.append(sql)
        return real_run(sql, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_runner_common, "run_duckdb_json", _spy_run)

    out_pq = tmp_path / "out.parquet"
    res = duckdb_stream_csv_to_parquet(
        tsv_path,
        out_pq,
        source_r2_key="raw/test/late_rfc4180.tsv",
        source_sha256=sha,
        delimiter="\t",
        has_header=True,
        rfc4180_quoting=True,
    )

    assert res.silver_rows == 26
    assert res.bad_rows == 0
    assert any("quote='\"'" in sql and "escape='\"'" in sql for sql in captured_sql)
    assert all("quote=''" not in sql for sql in captured_sql)
    tbl = pq.read_table(out_pq)
    assert tbl.num_rows == 26
    assert tbl.column("note").to_pylist()[-1] == 'North\t"Annex"'
