"""Offline regression tests for Wave 3 real-data canary fixes (F1 through F7)."""

from __future__ import annotations

import gzip
import io
import json
from pathlib import Path
import tarfile
from typing import Any
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli._runner_common import (
    read_delimited_text_checked,
    sniff_cvr_format_from_lines,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.normalize_r2_silver import run_tabular_cluster_family
from r2_silver_intake.intake.adapters.archive_unpacker import (
    inspect_and_classify_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_dominion_4row_csv
from r2_silver_intake.intake.adapters.json_structured import parse_structured_json_table
from r2_silver_intake.intake.adapters.tabular import (
    read_csv_text_strict,
    stream_tar_csv_bundle,
    strip_leading_hash_header,
)
from r2_silver_intake.intake.registry import normalize_col_name


class _FakeR2Client:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return "a" * 64, "b" * 32, len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def _table_to_parquet_bytes(table: pa.Table) -> bytes:
    buf = io.BytesIO()
    pq.write_table(table, buf)
    return buf.getvalue()


def _add_tar_bytes(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    tf.addfile(info, io.BytesIO(data))


def test_f1_stream_tar_blocks_cvr_parquets_and_enforces_row_cap(tmp_path: Path) -> None:
    """Tarrant-style tar.gz skips 15 ballot-level *_votes Parquets + oversized Parquets."""
    tar_path = tmp_path / "tarrant_bundle.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for idx in range(15):
            if idx % 3 == 0:
                tbl = pa.table({"cvr_guid": [f"g{idx}"], "votes": [1]})
            elif idx % 3 == 1:
                tbl = pa.table(
                    {
                        "sheet_id": ["s1"],
                        "contest_code": ["C1"],
                        "option_code": ["O1"],
                        "marks": [1],
                    }
                )
            else:
                tbl = pa.table({"CvrNumber": [idx], "TabulatorNum": [1]})
            _add_tar_bytes(
                tf, f"votes/ballot_{idx:02d}_votes.parquet", _table_to_parquet_bytes(tbl)
            )

        cvr_dims = pa.table({"contest_name": ["Mayor"], "total_ballots": [1234]})
        crossover = pa.table({"contest_pair": ["A|B"], "count": [56]})
        oversized = pa.table({"metric": [f"m{i}" for i in range(50)], "val": list(range(50))})

        _add_tar_bytes(tf, "agg/cvr_dims.parquet", _table_to_parquet_bytes(cvr_dims))
        _add_tar_bytes(tf, "agg/contest_crossover.parquet", _table_to_parquet_bytes(crossover))
        _add_tar_bytes(tf, "agg/too_big.parquet", _table_to_parquet_bytes(oversized))

    df, skipped = stream_tar_csv_bundle(
        tar_path,
        source_r2_key="raw/tx/tarrant_bundle.tar.gz",
        max_parquet_rows=20,
    )
    assert len(df) == 2
    assert set(df["_source_member"]) == {"agg/cvr_dims.parquet", "agg/contest_crossover.parquet"}

    reasons = {entry["member"]: entry["reason"] for entry in skipped}
    assert len([m for m, r in reasons.items() if r == "ballot_level_cvr_parquet_blocked"]) == 15
    assert reasons["agg/too_big.parquet"] == "parquet_exceeds_row_cap:50"


def test_f2_nested_singleton_wrapper_unwraps_and_rejects_oversized_single_row() -> None:
    """Delaware ExpressPoll singleton wrapper unwraps children; oversized 1-row wrapper fails."""
    nested = {
        "elections": [
            {
                "date": "2024-11-05",
                "id": "elec-2024g",
                "name": "2024 General Election",
                "source_as_of": "2024-11-06T00:00:00Z",
                "polling_places": [
                    {"id": "pp-1", "name": "Dover High", "county": "Kent"},
                    {"id": "pp-2", "name": "Newark Library", "county": "New Castle"},
                    {"id": "pp-3", "name": "Lewes Hall", "county": "Sussex"},
                ],
                "precincts": [{"id": "pr-1"}, {"id": "pr-2"}],
                "districts": [{"id": "d-1"}],
            }
        ]
    }
    df = parse_structured_json_table(nested, source_r2_key="raw/de/expresspoll_2024.json")
    assert len(df) == 3
    assert list(df["id"]) == ["pp-1", "pp-2", "pp-3"]
    assert list(df["parent_id"]) == ["elec-2024g"] * 3
    assert list(df["parent_name"]) == ["2024 General Election"] * 3
    assert list(df["date"]) == ["2024-11-05"] * 3
    assert list(df["source_as_of"]) == ["2024-11-06T00:00:00Z"] * 3

    # True 1-row wrapper (not from Step 8 fallback!) with >10 KiB cell must still fail closed.
    oversized_wrapper = {
        "elections": [
            {
                "id": "e1",
                "huge_payload": ["x" * 100 for _ in range(150)],
            }
        ]
    }
    with pytest.raises(ValueError, match="oversized_single_row_json_blob"):
        parse_structured_json_table(
            oversized_wrapper, source_r2_key="raw/de/oversized_wrapper.json"
        )


def test_f3_banner_header_index_and_leading_hash_stripping() -> None:
    """Caller delimiter + bad header_row_index still finds L1 header and strips leading #."""
    raw = b'Format#1\n#"Precinct_Name","Split_Name","Votes"\n"01-01","","1"\n'
    df, stats = read_delimited_text_checked(
        raw,
        delimiter=",",
        header_row_index=2,
        r2_key="raw/hi/media_2024.csv",
        return_stats=True,
    )
    assert list(df.columns) == ["Precinct_Name", "Split_Name", "Votes"]
    assert [normalize_col_name(c) for c in df.columns] == ["precinct_name", "split_name", "votes"]
    assert len(df) == 1
    assert df.iloc[0]["Precinct_Name"] == "01-01"
    assert df.iloc[0]["Votes"] == "1"
    assert stats["banner_rows"] == 1

    # Also verify real # headers stay intact while comment-style leading # is stripped.
    assert strip_leading_hash_header('#"Precinct_Name"') == "Precinct_Name"
    assert strip_leading_hash_header("#Precinct_Name") == "Precinct_Name"
    assert strip_leading_hash_header("#") == "#"
    assert strip_leading_hash_header("#1") == "#1"
    assert strip_leading_hash_header("# of Votes") == "# of Votes"

    # Strict tabular reader also strips leading # on col 0.
    tdf, _ = read_csv_text_strict(raw.decode("utf-8"), r2_key="raw/hi/media_2024.csv")
    assert list(tdf.columns) == ["Precinct_Name", "Split_Name", "Votes"]
    assert len(tdf) == 1


def test_f4_tabular_cluster_drops_audit_user_col_and_blocks_real_pii(tmp_path: Path) -> None:
    """RI-RLA-style 'Last Edited By' is dropped cleanly; real PII ('ssn') is still blocked."""
    ri_csv = b"County,Contest,Votes,Last Edited By\nProvidence,President,1200,clerk_a\n"
    bad_csv = b"County,ssn,Votes\nProvidence,123-45-6789,1\n"
    blobs = {
        "raw/ri/2024_general_presidential_audit.csv": ri_csv,
        "raw/ri/bad_pii.csv": bad_csv,
    }
    client = _FakeR2Client(blobs)
    rows = [
        {
            "r2_key": "raw/ri/2024_general_presidential_audit.csv",
            "sha256": "1" * 64,
            "stored_bytes": len(ri_csv),
            "source_group": "ri_rla",
            "header_sig": "ri_audit_sig",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/ri/bad_pii.csv",
            "sha256": "2" * 64,
            "stored_bytes": len(bad_csv),
            "source_group": "ri_rla",
            "header_sig": "ri_bad_sig",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
    ]
    report = run_tabular_cluster_family(
        rows,
        client=client,
        stage_dir=tmp_path,
        family="tabular",
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert report["processed_files"] == 1
    assert report["skipped_files"] == 1
    assert report["pii_quarantined_runtime_count"] == 1
    assert report["pii_quarantined_runtime_sample"] == ["raw/ri/bad_pii.csv"]

    # Confirm the dropped audit column is absent from the emitted Parquet.
    emitted_pqs = [
        p
        for p in (tmp_path / "silver" / "v1" / "tabular").glob("*.parquet")
        if not p.name.startswith("_")
    ]
    assert len(emitted_pqs) == 1
    out_df = pq.read_table(emitted_pqs[0]).to_pandas()
    assert "Last Edited By" not in out_df.columns
    assert "last_edited_by" not in out_df.columns
    assert len(out_df) == 1
    assert out_df["votes"].iloc[0] == "1200"


def test_f5_zip_with_many_json_and_extensionless_hash_classifies_json_zip(tmp_path: Path) -> None:
    """ZIP with 100 .json members + extensionless HASH file classifies as json_zip."""
    zpath = tmp_path / "bundle_json.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for i in range(100):
            zf.writestr(f"items/item_{i:03d}.json", json.dumps({"id": i, "val": i * 2}))
        zf.writestr("HASH", "abc123def456  item_000.json\n789012fed345  item_001.json\n")
        zf.writestr("NOTES", "This archive contains freeform release notes without delimiters.\n")

    info = inspect_and_classify_zip(zpath, r2_key="raw/test/bundle_json.zip")
    assert info["kind"] == "json_zip"
    assert len(info["selected_members"]) == 100
    assert "HASH" not in info["tabular_members"]
    assert "NOTES" not in info["tabular_members"]


def test_f6a_dominion_4row_mark_density_percentages_aggregate_cleanly() -> None:
    """Dominion 5.19+ optical mark density strings like '0 (0%)' and '1 (93%)' aggregate."""
    lines = [
        '"Election Export","5.19.1.1"',
        '"","","","President (Vote For=1)","President (Vote For=1)"',
        '"","","","Alice Smith","Bob Jones"',
        '"","","","DEM","REP"',
        '"CvrNumber","PrecinctPortion","CountingGroup","Alice Smith","Bob Jones"',
        '"1","P01","Election Day",="1 (93%)",="0 (0%)"',
        '"2","P01","Election Day",="0 (2%)",="1 (88.5%)"',
        '"3","P01","Election Day",="1 (95%)",="0 (0%)"',
    ]
    df = aggregate_dominion_4row_csv(
        lines,
        source_r2_key="raw/nj/dominion_519.csv",
        jurisdiction_name="Test County",
    )
    totals = df.groupby("selection_name")["votes"].sum().to_dict()
    assert totals == {"Alice Smith": 2, "Bob Jones": 1}


def test_f6b_ultra_wide_dominion_4row_zip_detected_across_all_sniffers(tmp_path: Path) -> None:
    """Ultra-wide (>35 KiB per header line) Dominion 4-row ZIP sniffs as dominion_csv_4row."""
    pad_contests = [f"Contest {i:03d} Very Long Descriptive Office Title Name" for i in range(900)]
    pad_choices = [f"Candidate Name {i:03d} For Office Position Ballot Line" for i in range(900)]
    row0 = '"Salem General","5.19.1.1"'
    row1 = '"","","",' + ",".join(f'"{c}"' for c in pad_contests)
    row2 = '"","","",' + ",".join(f'"{c}"' for c in pad_choices)
    row3 = '"","","",' + ",".join('"NON"' for _ in pad_contests)
    row4 = '"CvrNumber","TabulatorNum","BatchId",' + ",".join('"m"' for _ in pad_contests)
    row5 = '"1","1","1",' + ",".join('"0"' for _ in pad_contests)
    assert len(row1) > 35_000
    assert len(row2) > 35_000
    wide_csv = "\n".join([row0, row1, row2, row3, row4, row5]) + "\n"

    # Direct line sniffer (even when probe_csv_dialect_and_header truncates at 64 KiB)
    vfmt, delim = sniff_cvr_format_from_lines([row0, row1, row2, row3, row4, row5])
    assert vfmt == "dominion_csv_4row"
    assert delim == ","

    # Plain ZIP and gzipped member ZIP
    zpath_plain = tmp_path / "salem_wide.zip"
    with zipfile.ZipFile(zpath_plain, "w") as zf:
        zf.writestr("CvrExport.csv", wide_csv)
    assert sniff_cvr_zip_vendor_format(zpath_plain) == "dominion_csv_4row"
    cls_plain = inspect_and_classify_zip(zpath_plain, r2_key="raw/nj/salem_wide.zip")
    assert cls_plain["kind"] == "cvr_zip"
    assert "CvrExport.csv" in cls_plain["cvr_members"]

    zpath_gz = tmp_path / "salem_wide_gz.zip"
    with zipfile.ZipFile(zpath_gz, "w") as zf:
        zf.writestr("CvrExport.csv.gz", gzip.compress(wide_csv.encode("utf-8")))
    assert sniff_cvr_zip_vendor_format(zpath_gz) == "dominion_csv_4row"
    cls_gz = inspect_and_classify_zip(zpath_gz, r2_key="raw/nj/salem_wide_gz.zip")
    assert cls_gz["kind"] == "cvr_zip"
    assert "CvrExport.csv.gz" in cls_gz["cvr_members"]


def test_f7_ma_2row_party_subheader_and_nm_multiline_trailing_comma() -> None:
    """MA PD43+ 2-row party subheader folds cleanly; NM multiline trailing comma has bad_rows=0."""
    ma_csv = (
        'City/Town,Ward,Pct,"Cand A","Cand B"\n'
        ",,,Democratic,Republican\n"
        "Abington,-,1,100,200\n"
        "Acton,-,2,150,175\n"
    )
    ma_df, ma_stats = read_csv_text_strict(ma_csv, r2_key="raw/ma/pd43plus.csv", max_bad_rows=0)
    assert list(ma_df.columns) == [
        "City/Town",
        "Ward",
        "Pct",
        "Cand A (Democratic)",
        "Cand B (Republican)",
    ]
    assert len(ma_df) == 2
    assert ma_stats["header_rows"] == 2
    assert ma_stats["bad_rows"] == 0

    nm_csv = (
        "County,Description,Votes\n"
        'Bernalillo,"Line 1\nLine 2\nLine 3",42,\n'
        'Santa Fe,"Single line note",19,\n'
        'Dona Ana,"Another\nmultiline note",31,\n'
    )
    nm_df, nm_stats = read_csv_text_strict(nm_csv, r2_key="raw/nm/MUX.csv", max_bad_rows=0)
    assert list(nm_df.columns) == ["County", "Description", "Votes"]
    assert len(nm_df) == 3
    assert nm_stats["bad_rows"] == 0
    assert nm_stats["has_trailing_comma"] is True
    assert nm_df["Votes"].tolist() == ["42", "19", "31"]
