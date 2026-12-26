"""W5 FE-Tabular tests: banner/date-pivoted headers, spacer drops, DuckDB strict_mode, gap meta."""

from __future__ import annotations

import hashlib

import pandas as pd
import pyarrow.parquet as pq
import pytest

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
    """Negative controls keep valid sparse headers and reject date-containing data rows."""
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

    # Data row containing dates without >= 2 semantic header tokens in non_date_h is rejected.
    date_data_csv = "Report Title,,,\nAdams,P01,10/19/2026,100\nBaker,P02,10/20/2026,200\n"
    cleaned_dd, cstats_dd = strip_all_blank_csv_rows_and_banner(date_data_csv, delimiter=",")
    assert cstats_dd["banner_rows_stripped"] == 0
    assert cleaned_dd == date_data_csv

    # Date-pivoted candidate header with no numeric/date contrast in r_next is rejected.
    rows_no_contrast = [
        ["Election Date", "Report Date", "", "", ""],
        ["11/03/2026", "11/2/2026", "", "", ""],
        ["Jurisdiction", "Total", "10/19/2026", "10/20/2026", "Notes"],
        ["Adams", "Alpha", "Beta", "Gamma", "Delta"],
    ]
    assert _is_banner_above_header_rows(rows_no_contrast, 2) is False


def test_drop_empty_placeholder_columns_behavior() -> None:
    """Drops only 100%-empty blank or ``Unnamed: N`` columns, preserving dup-safe attrs."""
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

    # Duplicate placeholder column names handled positionally without raising.
    dup = pd.DataFrame([["Adams", "", "keep"], ["Baker", "   ", ""]], columns=["County", "", ""])
    dup_out = drop_empty_placeholder_columns(dup)
    assert list(dup_out.columns) == ["County", ""]
    assert dup_out.iloc[0, 1] == "keep"

    # Empty (0-row) frame is returned unchanged.
    empty = pd.DataFrame(columns=["County", "", "Unnamed: 2"])
    assert list(drop_empty_placeholder_columns(empty).columns) == ["County", "", "Unnamed: 2"]


def test_duckdb_stream_csv_strict_mode_false_recovers_unescaped_quotes(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """strict_mode=False appends strict_mode=false, keeps store_rejects=true, bad_rows == 0."""
    from pathlib import Path

    from r2_silver_intake.cli import _runner_common

    root = Path(str(tmp_path))
    csv_path = root / "unescaped_quotes.csv"
    csv_bytes = b'county,note,votes\nAdams,"North "Annex", East",120\nBaker,"City Hall",80\n'
    csv_path.write_bytes(csv_bytes)
    sha = hashlib.sha256(csv_bytes).hexdigest()

    out_strict = root / "strict.parquet"
    with pytest.raises(ValueError, match="csv_rejects_exceeded:1>0"):
        duckdb_stream_csv_to_parquet(
            csv_path,
            out_strict,
            source_r2_key="raw/test/unescaped.csv",
            source_sha256=sha,
        )

    captured_sql: list[str] = []
    real_run = _runner_common.run_duckdb_json

    def _spy(sql: str, *args: object, **kwargs: object) -> list[dict[str, object]]:
        captured_sql.append(sql)
        return real_run(sql, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_runner_common, "run_duckdb_json", _spy)
    out_lenient = root / "lenient.parquet"
    res = duckdb_stream_csv_to_parquet(
        csv_path,
        out_lenient,
        source_r2_key="raw/test/unescaped.csv",
        source_sha256=sha,
        strict_mode=False,
    )
    assert captured_sql
    assert "strict_mode=false" in captured_sql[-1]
    assert "store_rejects=true" in captured_sql[-1]
    assert res.bad_rows == 0
    assert res.silver_rows == 2
    df = pq.read_table(out_lenient).to_pandas()
    assert len(df) == 2
    assert df["county"].tolist() == ["Adams", "Baker"]
    assert df.iloc[1]["note"] == "City Hall"
    assert df.iloc[1]["votes"] == "80"


def test_extract_df_gap_meta_dropped_empty_geometry() -> None:
    """Includes dropped_empty_null_geometry_features only when strictly positive."""
    assert extract_df_gap_meta(None) == {}

    df_zero = pd.DataFrame({"a": [1]})
    df_zero.attrs["dropped_empty_null_geometry_features"] = 0
    assert extract_df_gap_meta(df_zero) == {}

    df_pos = pd.DataFrame({"a": [1]})
    df_pos.attrs["exceeded_transfer_limit"] = True
    df_pos.attrs["source_gaps"] = ["gap_a"]
    df_pos.attrs["dropped_empty_null_geometry_features"] = 7
    assert extract_df_gap_meta(df_pos) == {
        "exceeded_transfer_limit": True,
        "source_gaps": ["gap_a"],
        "dropped_empty_null_geometry_features": 7,
    }
