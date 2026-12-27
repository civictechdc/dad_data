"""Offline regression tests for Wave 3 real-data canary fixes (F1 through F7)."""

from __future__ import annotations

import gzip
import io
import json
from pathlib import Path
import tarfile
from typing import Any
import zipfile

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli._runner_common import (
    _read_csv_checked_once,
    read_delimited_text_checked,
    sniff_cvr_format_from_lines,
    sniff_cvr_zip_vendor_format,
)
from r2_silver_intake.cli.normalize_r2_silver import run_tabular_cluster_family
from r2_silver_intake.intake.adapters.archive_unpacker import (
    inspect_and_classify_zip,
    parse_cvr_zip,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    aggregate_cvr_zip_bytes,
    aggregate_dominion_4row_csv,
)
from r2_silver_intake.intake.adapters.json_structured import parse_structured_json_table
from r2_silver_intake.intake.adapters.tabular import (
    classify_excel_sheet_role,
    read_csv_text_strict,
    stream_tar_csv_bundle,
    strip_leading_hash_header,
)
from r2_silver_intake.intake.registry import normalize_col_name
from r2_silver_intake.intake.schema_probe import probe_csv_dialect_and_header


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

    # Also verify ballot_id + co-occurring CVR column guard on Parquet metadata.
    tar_bid = tmp_path / "ballot_id_bundle.tar.gz"
    with tarfile.open(tar_bid, "w:gz") as tf:
        bid_tbl = pa.table({"ballot_id": ["b1", "b2"], "precinct_id": ["p1", "p2"]})
        ok_tbl = pa.table({"precinct_id": ["p1"], "total_votes": [10]})
        _add_tar_bytes(tf, "bad.parquet", _table_to_parquet_bytes(bid_tbl))
        _add_tar_bytes(tf, "good.parquet", _table_to_parquet_bytes(ok_tbl))
    bid_df, bid_skip = stream_tar_csv_bundle(tar_bid, source_r2_key="raw/tx/ballot_id.tar.gz")
    assert len(bid_df) == 1
    assert set(bid_df["_source_member"]) == {"good.parquet"}
    assert bid_skip == [{"member": "bad.parquet", "reason": "ballot_level_cvr_parquet_blocked"}]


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

    # Finding 4: do NOT short-circuit on _TABULAR_WRAPPER_KEYS order ("history" before
    # "polling_places"); pick the largest >=2-row child list!
    history_smaller = {
        "elections": [
            {
                "id": "e2",
                "history": [{"ts": "t1"}, {"ts": "t2"}],
                "polling_places": [{"id": f"pp-{i}"} for i in range(5)],
            }
        ]
    }
    df_largest = parse_structured_json_table(
        history_smaller, source_r2_key="raw/de/history_vs_polling.json"
    )
    assert len(df_largest) == 5
    assert list(df_largest["id"]) == [f"pp-{i}" for i in range(5)]
    assert list(df_largest["parent_id"]) == ["e2"] * 5

    # Step 2 (top-level list len 1) and Step 4 (data.results len 1) also unwrap.
    step2 = [{"id": "root2", "items": [{"k": "a"}, {"k": "b"}, {"k": "c"}]}]
    df_s2 = parse_structured_json_table(step2, source_r2_key="raw/test/step2.json")
    assert len(df_s2) == 3
    assert list(df_s2["k"]) == ["a", "b", "c"]
    assert list(df_s2["id"]) == ["root2"] * 3

    step4 = {"data": {"results": [{"id": "root4", "records": [{"v": 1}, {"v": 2}]}]}}
    df_s4 = parse_structured_json_table(step4, source_r2_key="raw/test/step4.json")
    assert len(df_s4) == 2
    assert list(df_s4["v"]) == ["1", "2"]
    assert list(df_s4["id"]) == ["root4"] * 2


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

    # Strict tabular reader also strips leading # on col 0 (even with embedded comma).
    tdf, _ = read_csv_text_strict(raw.decode("utf-8"), r2_key="raw/hi/media_2024.csv")
    assert list(tdf.columns) == ["Precinct_Name", "Split_Name", "Votes"]
    assert len(tdf) == 1

    raw_comma_hdr = '#"Precinct, Name","Votes"\n"01-01","10"\n'
    cdf, _ = read_csv_text_strict(raw_comma_hdr, r2_key="raw/hi/comma_hdr.csv")
    assert list(cdf.columns) == ["Precinct, Name", "Votes"]
    assert cdf.iloc[0]["Precinct, Name"] == "01-01"

    # Finding 6: _read_csv_checked_once fallback reuses eff_text_for_pandas.
    ragged_hash = '#"Precinct, Name","Votes"\n"01-01","10"\n"BAD","1","EXTRA"\n'
    fb_df, fb_bad = _read_csv_checked_once(
        ragged_hash,
        sep=",",
        header=0,
        names=None,
        skiprows=0,
        quoting=0,
        bad_rows_allowed=1,
    )
    assert list(fb_df.columns) == ["Precinct, Name", "Votes"]
    assert fb_bad == 1
    assert len(fb_df) == 1

    # Finding 6: reject stale caller_idx=1 when row 0 has no non-year numeric cell and
    # cand_row has a pure numeric non-year cell (3-col row that wouldn't look headerless).
    raw_stale = b"County,Office,Party\nAdams,Mayor,42\nBaker,Clerk,DEM\n"
    st_df, st_stats = read_delimited_text_checked(
        raw_stale,
        delimiter=",",
        header_row_index=1,
        r2_key="raw/test/stale_hdr.csv",
        return_stats=True,
    )
    assert list(st_df.columns) == ["County", "Office", "Party"]
    assert len(st_df) == 2
    assert st_stats["banner_rows"] == 0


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

    # Finding 2: benign_cols aliasing via sanitize_dataframe_for_silver prevents poisoning
    # healthy siblings in the same cluster.
    law_ok = b"state,general_voterid\nRI,1\n"
    law_bad = b"state,general_voterid,ssn\nRI,1,123-45-6789\n"
    law_client = _FakeR2Client(
        {
            "raw/jloffredo/law_ok.csv": law_ok,
            "raw/jloffredo/law_bad.csv": law_bad,
        }
    )
    law_dir = tmp_path / "law_stage"
    law_dir.mkdir()
    law_rep = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/jloffredo/law_ok.csv",
                "sha256": "3" * 64,
                "stored_bytes": len(law_ok),
                "source_group": "jloffredo_law",
                "header_sig": "law_sig",
                "delimiter": ",",
                "header_row_index": 0,
                "encoding": "utf-8",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
            },
            {
                "r2_key": "raw/jloffredo/law_bad.csv",
                "sha256": "4" * 64,
                "stored_bytes": len(law_bad),
                "source_group": "jloffredo_law",
                "header_sig": "law_sig",
                "delimiter": ",",
                "header_row_index": 0,
                "encoding": "utf-8",
                "license_class": "open_academic_civic",
                "quarantine_reason": "",
            },
        ],
        client=law_client,
        stage_dir=law_dir,
        family="tabular",
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
    )
    assert law_rep["processed_files"] == 1
    assert law_rep["skipped_files"] == 1
    assert law_rep["pii_quarantined_runtime_sample"] == ["raw/jloffredo/law_bad.csv"]
    law_pqs = [
        p
        for p in (law_dir / "silver" / "v1" / "tabular").glob("*.parquet")
        if not p.name.startswith("_")
    ]
    assert len(law_pqs) == 1
    law_out = pq.read_table(law_pqs[0]).to_pandas()
    assert "general_voterid" not in law_out.columns
    assert "general_voter_ident_policy" in law_out.columns
    assert len(law_out) == 1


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

    # Direct line sniffer (even when probe_csv_dialect_and_header truncates at 64 KiB)
    vfmt, delim = sniff_cvr_format_from_lines([row0, row1, row2, row3, row4, row5])
    assert vfmt == "dominion_csv_4row"
    assert delim == ","

    # Finding 5: IPv4 strings or <4 lines must NOT false-positive as dominion_csv_4row.
    ipv4_vfmt, _ = sniff_cvr_format_from_lines(
        ["Scanner1,192.168.1.10,OK", "a,b,c", "1,2,3", "4,5,6"]
    )
    assert ipv4_vfmt == "ess_cvr_csv"
    short_vfmt, _ = sniff_cvr_format_from_lines([row0, row1])
    assert short_vfmt == "ess_cvr_csv"

    # Finding 3: non-CvrExport filename forces inspect_and_classify_zip to use
    # read_zip_member_head_bytes; test BOTH parse_cvr_zip AND aggregate_cvr_zip_bytes
    # on plain AND .csv.gz members with real vote rows!
    row5_voted = '"1","1","1","1",' + ",".join('"0"' for _ in pad_contests[1:])
    wide_voted_csv = "\n".join([row0, row1, row2, row3, row4, row5_voted]) + "\n"

    zpath_plain = tmp_path / "salem_wide.zip"
    with zipfile.ZipFile(zpath_plain, "w") as zf:
        zf.writestr("export_data.csv", wide_voted_csv)
    assert sniff_cvr_zip_vendor_format(zpath_plain) == "dominion_csv_4row"
    cls_plain = inspect_and_classify_zip(zpath_plain, r2_key="raw/nj/salem_wide.zip")
    assert cls_plain["kind"] == "cvr_zip"
    assert "export_data.csv" in cls_plain["cvr_members"]
    p_df = parse_cvr_zip(
        zpath_plain,
        source_r2_key="raw/nj/salem_wide.zip",
        state_abbr="NJ",
        county_or_jurisdiction="Salem",
    )
    assert not p_df.empty
    assert int(p_df["votes"].sum()) == 1
    assert p_df["selection_name"].iloc[0] == pad_choices[0]

    zpath_gz = tmp_path / "salem_wide_gz.zip"
    with zipfile.ZipFile(zpath_gz, "w") as zf:
        zf.writestr("export_data.csv.gz", gzip.compress(wide_voted_csv.encode("utf-8")))
    assert sniff_cvr_zip_vendor_format(zpath_gz) == "dominion_csv_4row"
    cls_gz = inspect_and_classify_zip(zpath_gz, r2_key="raw/nj/salem_wide_gz.zip")
    assert cls_gz["kind"] == "cvr_zip"
    assert "export_data.csv.gz" in cls_gz["cvr_members"]
    gz_parse_df = parse_cvr_zip(
        zpath_gz,
        source_r2_key="raw/nj/salem_wide_gz.zip",
        state_abbr="NJ",
        county_or_jurisdiction="Salem",
    )
    assert not gz_parse_df.empty
    assert int(gz_parse_df["votes"].sum()) == 1

    gz_agg_df = aggregate_cvr_zip_bytes(
        zpath_gz.read_bytes(),
        source_r2_key="raw/nj/salem_wide_gz.zip",
        vendor_format="dominion_csv_4row",
        jurisdiction_name="Salem, NJ",
    )
    assert not gz_agg_df.empty
    assert int(gz_agg_df["votes"].sum()) == 1
    assert gz_agg_df["selection_name"].iloc[0] == pad_choices[0]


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

    # Finding 1: reject 2-row subheader false positives (total/$/%/N/A/- markers, blank col 0
    # in row 1, or non-numeric data under sub_cols).
    fp_total = "Name,GroupA,GroupB\n,Total,Share%\nAbington,100,200\nActon,150,175\n"
    fp_total_df, fp_total_stats = read_csv_text_strict(fp_total, r2_key="raw/test/fp_total.csv")
    assert list(fp_total_df.columns) == ["Name", "GroupA", "GroupB"]
    assert fp_total_stats["header_rows"] == 1
    assert len(fp_total_df) == 3

    fp_blank_r1 = "Name,GroupA,GroupB\n,North,South\n,100,200\nActon,150,175\n"
    fp_blank_df, fp_blank_stats = read_csv_text_strict(
        fp_blank_r1, r2_key="raw/test/fp_blank_r1.csv"
    )
    assert list(fp_blank_df.columns) == ["Name", "GroupA", "GroupB"]
    assert fp_blank_stats["header_rows"] == 1

    fp_text_r1 = "Name,GroupA,GroupB\n,North,South\nAbington,East,West\nActon,Up,Down\n"
    fp_text_df, fp_text_stats = read_csv_text_strict(fp_text_r1, r2_key="raw/test/fp_text_r1.csv")
    assert list(fp_text_df.columns) == ["Name", "GroupA", "GroupB"]
    assert fp_text_stats["header_rows"] == 1

    # Finding 7: exact integer math for trailing-comma detection (2 of 3 rows = 66.7% < 90%).
    mixed_tc = "County,Note,Votes\nAdams,ok,10,\nBaker,ok,20,\nClark,ok,30\n"
    with pytest.raises(ValueError, match="csv_bad_rows_exceeded"):
        read_csv_text_strict(mixed_tc, r2_key="raw/test/mixed_tc.csv", max_bad_rows=0)
    mixed_df, mixed_stats = read_csv_text_strict(
        mixed_tc, r2_key="raw/test/mixed_tc.csv", max_bad_rows=2
    )
    assert mixed_stats["has_trailing_comma"] is False
    assert mixed_stats["bad_rows"] == 2
    assert len(mixed_df) == 1


def test_c1_trailing_comma_semicolons_in_quoted_prose_prefers_comma() -> None:
    """Short trailing-comma CSV with semicolons in quoted prose still selects comma."""
    nm_clx_csv = (
        "RaceID,RaceName,County,Precinct,ChoiceID,ChoiceName,Party,Votes,"
        "TotalVotes,BallotOrder,IsWriteIn,QuestionText,RaceType\n"
        '1,"Constitutional Amendment 1; shall property tax exemptions apply; '
        'and replace prior wording?",Bernalillo,001,10,Yes,NP,100,150,1,N,'
        '"Full text; clause A; clause B; clause C",CA,\n'
        '2,"Constitutional Amendment 1; shall property tax exemptions apply; '
        'and replace prior wording?",Santa Fe,002,11,No,NP,50,150,2,N,'
        '"Full text; clause A; clause B; clause C",CA,\n'
    )
    probe = probe_csv_dialect_and_header(nm_clx_csv, r2_key="raw/nm/CLX.csv")
    assert probe.delimiter == ","
    assert probe.header_row_index == 0
    assert probe.has_header is True
    assert probe.has_trailing_comma is True

    # Genuine semicolon-delimited CSV must continue selecting ";".
    semi_csv = "State;County;Votes\nVA;Fairfax;100\nVA;Loudoun;200\n"
    semi_probe = probe_csv_dialect_and_header(semi_csv, r2_key="raw/va/semi.csv")
    assert semi_probe.delimiter == ";"


def test_c2_sparse_cover_sheet_classified_doc_sheet_preserving_2col_lookup() -> None:
    """Sparse cover/title sheet becomes doc_sheet; genuine 2-col lookup table stays data."""
    cover_df = pd.DataFrame(
        [
            ["Page: 1 of 96", None, None, None, "2024-11-19 14:22:05"],
            [None, "Statement of Votes Cast", None, None, None],
            [None, "General Election", None, None, None],
            [None, "Salt Lake County", None, None, None],
            [None, "2024-11-05", None, None, None],
            [None, "Official Final Results", None, None, None],
            [None, "Unofficial Summary", None, None, None],
            [None, "Clerk Division", None, None, None],
        ]
    )
    assert classify_excel_sheet_role("Sheet1", cover_df) == "doc_sheet"

    lookup_df = pd.DataFrame(
        [
            ["Code", "Label"],
            ["DEM", "Democratic"],
            ["REP", "Republican"],
            ["LIB", "Libertarian"],
            ["GRN", "Green"],
            ["NON", "Nonpartisan"],
        ]
    )
    assert classify_excel_sheet_role("PartyCodes", lookup_df) == "data"
