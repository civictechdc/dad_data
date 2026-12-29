"""Wave 1A parity & planted negative-control tests for ``dd-h5wc`` and ``dd-qib7``.

Verifies symmetric ``TarMemberBudget`` caps, lossless wide-union JSON folding, unified
non-``%PDF-`` ``.pdf`` sniffing, bounded archive-member reads across runners, namespace-safe
Hart ``<Cvr>`` detection, and fail-closed ``UnsafeElectionXML``/``UnsafeElectionMember``
propagation. Uses pure DI and ``tmp_path`` fixtures (zero monkey-patching, zero R2 I/O).
"""

from __future__ import annotations

import bz2
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
import zipfile

import pandas as pd
import pytest

from r2_silver_intake.cli._cvr_archive_helpers import _magic_sniff_kind
from r2_silver_intake.cli._runner_common import sniff_cvr_zip_vendor_format
from r2_silver_intake.cli.normalize_r2_chunked import (
    _parse_cvr_file_path,
    _stream_cvr_tar_path,
    _stream_cvr_zip_path,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import _read_rescued_tabular_file
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    _parse_private_cvr_zip,
    _process_private_archive,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    classify_empty_cvr_zip_reason,
    parse_cvr_zip,
    unpack_openelections_tar_bundle,
)
from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_cvr_zip_bytes
from r2_silver_intake.intake.adapters.tabular import stream_tar_csv_bundle
from r2_silver_intake.intake.archive_safety import (
    UnsafeElectionMember,
    UnsafeElectionXML,
    ZipMemberBudget,
    combine_or_fold_wide_frames,
    is_hart_or_nist_cvr_xml_head,
    is_real_pdf_bytes,
    is_real_pdf_path,
    is_real_pdf_zip_member,
    read_bounded_zip_member,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_tar(path: Path, members: dict[str, bytes], *, mode: str = "w:gz") -> Path:
    with tarfile.open(path, mode) as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_zip(path: Path, members: dict[str, bytes]) -> Path:
    path.write_bytes(_zip_bytes(members))
    return path


def _minimal_xlsx_bytes(*, evil_entry: str | None = None, pad_bytes: int = 0) -> bytes:
    entries: dict[str, bytes] = {
        "[Content_Types].xml": (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Default Extension="xml" ContentType="application/xml"/>'
            b'<Default Extension="rels" '
            b'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            b'<Override PartName="/xl/workbook.xml" '
            b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            b'<Override PartName="/xl/worksheets/sheet1.xml" '
            b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            b"</Types>"
        ),
        "_rels/.rels": (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId1" '
            b'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            b'relationships/officeDocument" '
            b'Target="xl/workbook.xml"/></Relationships>'
        ),
        "xl/workbook.xml": (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            b'<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="rId1" '
            b'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            b'relationships/worksheet" '
            b'Target="worksheets/sheet1.xml"/></Relationships>'
        ),
        "xl/worksheets/sheet1.xml": (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            b'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>precinct</t></is></c>'
            b'<c r="B1" t="inlineStr"><is><t>votes</t></is></c></row>'
            b'<row r="2"><c r="A2" t="inlineStr"><is><t>001</t></is></c>'
            b'<c r="B2"><v>42</v></c></row></sheetData></worksheet>'
        ),
    }
    if evil_entry is not None:
        entries[evil_entry] = b"<evil/>"
    if pad_bytes > 0:
        entries["xl/pad.xml"] = b" " * pad_bytes
    return _zip_bytes(entries)


def _dominion_4row_csv_bytes(version: str = "5.19.7.5") -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    prefix = [""] * 8
    writer.writerow(["", "Salem General 2024", f'="{version}"'])
    writer.writerow([*prefix, "Question 1", ""])
    writer.writerow([*prefix, "Yes", "No"])
    writer.writerow(
        [
            "",
            '="CvrNumber"',
            '="TabulatorNum"',
            '="BatchId"',
            '="RecordId"',
            '="CountingGroup"',
            '="PrecinctPortion"',
            '="BallotType"',
            "",
            "",
        ]
    )
    for idx, marks in enumerate(((1, 0), (0, 1), (0, 1)), 1):
        writer.writerow(
            [
                "",
                idx,
                '="17"',
                3,
                idx,
                '="Mail"',
                '="001"',
                "BS1",
                *(f'="{m}"' for m in marks),
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _vote_map(df: pd.DataFrame) -> dict[tuple[str, str], int]:
    return {
        (str(row.contest_name), str(row.selection_name)): int(row.votes)
        for row in df.itertuples(index=False)
    }


# ---------------------------------------------------------------------------
# dd-h5wc: Symmetric TarMemberBudget & Lossless Wide-Union Folding
# ---------------------------------------------------------------------------


def test_wide_heterogeneous_tar_folds_losslessly_in_both_runners(tmp_path: Path) -> None:
    """MA PD43-style heterogeneous wide tar (>120 union cols) folds losslessly in both runners."""
    members: dict[str, bytes] = {}
    expected_precinct_votes: dict[str, int] = {}
    for p_idx in range(1, 16):
        cands = [f"cand_p{p_idx:02d}_{c}" for c in range(10)]
        header = ",".join(["city_town", "ward", "pct", *cands])
        votes = [str(p_idx * 10 + c) for c in range(10)]
        row = ",".join([f"Town{p_idx:02d}", "1", str(p_idx), *votes])
        summary = ",".join(["Total", "", "", *[str(p_idx * 10 + c) for c in range(10)]])
        members[f"pd43_contest_{p_idx:02d}.csv"] = f"{header}\n{row}\n{summary}\n".encode()
        expected_precinct_votes[f"pd43_contest_{p_idx:02d}.csv"] = p_idx * 10

    tar_path = _write_tar(tmp_path / "ma_pd43_wide.tar.gz", members)

    # 1. unpack_openelections_tar_bundle: must fold instead of raising tar_bundle_exceeds_cell_limit
    oe_res = unpack_openelections_tar_bundle(
        tar_path,
        source_r2_key="raw/ma/ma_pd43_wide.tar.gz",
        source_sha256="a" * 64,
    )
    oe_df = oe_res["tabular_df"]
    assert oe_res["members_ingested"] == 15
    assert "row_json" in oe_df.columns
    assert "source_cols_json" in oe_df.columns
    assert "is_summary_row" in oe_df.columns
    assert oe_df["is_summary_row"].dtype == bool
    assert len(oe_df.columns) <= 10
    assert len(oe_df) == 30  # 15 precinct rows + 15 summary rows

    recovered_oe: dict[str, int] = {}
    for row in oe_df.to_dict(orient="records"):
        payload = json.loads(row["row_json"])
        if not str(payload.get("city_town", "")).lower().startswith("total"):
            member = str(row["_source_member"])
            m_idx = int(member.split("_")[-1].split(".")[0])
            recovered_oe[member] = int(payload[f"cand_p{m_idx:02d}_0"])
    assert recovered_oe == expected_precinct_votes

    # 2. stream_tar_csv_bundle: symmetric lossless folding + subtotal dropping
    stats: dict[str, int] = {}
    tab_df, tab_skipped = stream_tar_csv_bundle(
        tar_path,
        source_r2_key="raw/ma/ma_pd43_wide.tar.gz",
        stats_out=stats,
    )
    assert tab_skipped == []
    assert stats["subtotals_dropped"] == 15
    assert "row_json" in tab_df.columns
    assert "_source_cols_json" in tab_df.columns
    assert len(tab_df.columns) == 4
    assert len(tab_df) == 15

    recovered_tab: dict[str, int] = {}
    for row in tab_df.to_dict(orient="records"):
        payload = json.loads(row["row_json"])
        member = str(row["_source_member"])
        m_idx = int(member.split("_")[-1].split(".")[0])
        recovered_tab[member] = int(payload[f"cand_p{m_idx:02d}_0"])
    assert recovered_tab == expected_precinct_votes


def test_narrow_homogeneous_tar_preserves_typed_columns_in_both_runners(tmp_path: Path) -> None:
    """Narrow homogeneous tars keep native typed columns instead of folding to JSON."""
    members = {
        f"precinct_{i}.csv": (
            f"precinct,office,candidate,votes\n00{i},Mayor,Alice,{10 + i}\n"
            f"00{i},Ballots Cast,All,{20 + i}\n"
        ).encode()
        for i in range(1, 5)
    }
    tar_path = _write_tar(tmp_path / "narrow_homog.tar.gz", members)

    oe_res = unpack_openelections_tar_bundle(tar_path, source_r2_key="raw/narrow_homog.tar.gz")
    oe_df = oe_res["tabular_df"]
    assert "row_json" not in oe_df.columns
    assert {"precinct", "office", "candidate", "votes", "is_summary_row"}.issubset(oe_df.columns)
    assert oe_df["is_summary_row"].dtype == bool
    assert oe_df["is_summary_row"].sum() == 4
    assert len(oe_df) == 8

    tab_df, tab_skipped = stream_tar_csv_bundle(tar_path, source_r2_key="raw/narrow_homog.tar.gz")
    assert tab_skipped == []
    assert "row_json" not in tab_df.columns
    assert {"precinct", "office", "candidate", "votes", "_source_cols_json"}.issubset(
        tab_df.columns
    )
    assert len(tab_df) == 8


def test_combine_or_fold_wide_frames_respects_cell_threshold_and_single_frame_guard() -> None:
    f1 = pd.DataFrame(
        {
            "a": pd.Series([1, pd.NA, 3], dtype="Int64"),
            "b": pd.Series([True, pd.NA, False], dtype="boolean"),
            "_source_member": ["m1"] * 3,
        }
    )
    f2 = pd.DataFrame(
        {
            "a": pd.Series([7, 8, 9], dtype="Int64"),
            "c": pd.Series([10, pd.NA, 12], dtype="Int64"),
            "_source_member": ["m2"] * 3,
        }
    )
    # Actual cells = 9 + 9 = 18 <= 20; union cells = 4 * 6 = 24 > 20 -> folds cleanly with Int64/NA.
    folded = combine_or_fold_wide_frames([f1, f2], wide_col_threshold=120, max_table_cells=20)
    assert "row_json" in folded.columns
    assert len(folded) == 6
    assert json.loads(folded.loc[0, "row_json"]) == {"a": "1", "b": "True"}
    assert json.loads(folded.loc[1, "row_json"]) == {"a": "", "b": ""}
    assert json.loads(folded.loc[4, "row_json"]) == {"a": "8", "c": ""}

    # Non-sparse multi-frame actual cells exceeding max_table_cells must still fail closed.
    with pytest.raises(ValueError, match="tar_bundle_exceeds_cell_limit"):
        combine_or_fold_wide_frames([f1, f2], wide_col_threshold=120, max_table_cells=15)

    with pytest.raises(ValueError, match="tar_bundle_exceeds_cell_limit"):
        combine_or_fold_wide_frames([f1], wide_col_threshold=120, max_table_cells=5)


def test_stream_tar_csv_bundle_enforces_budget_and_safety_negative_controls(
    tmp_path: Path,
) -> None:
    """Planted negative controls: per-member, cumulative, gzip bomb, traversal, and OOXML."""
    csv_body = b"precinct,office,votes\n001,Mayor,10\n"
    doc_body = b"%PDF-1.7\n" + b"x" * 256
    budget_tar = _write_tar(
        tmp_path / "budget.tar.gz",
        {"notes.pdf": doc_body, "good.csv": csv_body},
    )
    exact_cap = len(doc_body) + len(csv_body)

    # Positive boundary: ignored PDF larger than max_member_bytes still fits total budget.
    df_ok, skipped_ok = stream_tar_csv_bundle(
        budget_tar,
        source_r2_key="raw/budget.tar.gz",
        max_member_bytes=len(csv_body),
        max_total_bytes=exact_cap,
    )
    assert skipped_ok == []
    assert df_ok["precinct"].tolist() == ["001"]

    # Negative controls: 1 byte below per-member cap or cumulative cap fails closed.
    for m_cap, t_cap in ((len(csv_body) - 1, exact_cap), (len(csv_body), exact_cap - 1)):
        with pytest.raises(ValueError, match="decompression_limit_exceeded"):
            stream_tar_csv_bundle(
                budget_tar,
                source_r2_key="raw/budget.tar.gz",
                max_member_bytes=m_cap,
                max_total_bytes=t_cap,
            )

    # Gzip bomb inside tar (.csv.gz): tiny outer size, expanded size exceeds cap.
    bomb_payload = b"precinct,votes\n" + b"001,10\n" * 400
    gz_bomb = gzip.compress(bomb_payload)
    assert len(gz_bomb) < 512 < len(bomb_payload)
    bomb_tar = _write_tar(tmp_path / "gz_bomb.tar.gz", {"bomb.csv.gz": gz_bomb})
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        stream_tar_csv_bundle(
            bomb_tar,
            source_r2_key="raw/gz_bomb.tar.gz",
            max_member_bytes=512,
            max_total_bytes=4096,
        )

    # Failed inner expansion still charges cumulative budget so subsequent member trips cap.
    ragged_raw = b"precinct,office,votes\n" + b"001,Mayor,10\n" * 80 + b"002,Mayor,2,extra,cols\n"
    charge_tar = _write_tar(
        tmp_path / "charge.tar.gz",
        {"bad.csv.gz": gzip.compress(ragged_raw), "next.csv": b"county,votes\nAda,7\n"},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        stream_tar_csv_bundle(
            charge_tar,
            source_r2_key="raw/charge.tar.gz",
            max_total_bytes=len(ragged_raw),
        )

    # Tar-slip traversal rejected fail-closed.
    evil_tar = _write_tar(tmp_path / "evil.tar", {"../escape.csv": csv_body}, mode="w")
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        stream_tar_csv_bundle(evil_tar, source_r2_key="raw/evil.tar")

    # Nested OOXML traversal & zip-bomb expansion inside .xlsx rejected fail-closed.
    evil_xlsx_tar = _write_tar(
        tmp_path / "evil_xlsx.tar.gz",
        {"book.xlsx": _minimal_xlsx_bytes(evil_entry="../escape.xml")},
    )
    with pytest.raises(ValueError, match="Unsafe archive member path"):
        stream_tar_csv_bundle(evil_xlsx_tar, source_r2_key="raw/evil_xlsx.tar.gz")

    bomb_xlsx_tar = _write_tar(
        tmp_path / "bomb_xlsx.tar.gz",
        {"book.xlsx": _minimal_xlsx_bytes(pad_bytes=20_000)},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        stream_tar_csv_bundle(
            bomb_xlsx_tar,
            source_r2_key="raw/bomb_xlsx.tar.gz",
            max_member_bytes=4096,
            max_total_bytes=8192,
        )


# ---------------------------------------------------------------------------
# dd-qib7: Unified .pdf Sniff, Bounded Member Reads, Hart <Cvr>, UnsafeElection
# ---------------------------------------------------------------------------


def test_disguised_dominion_pdf_ingests_and_real_pdf_ignored_across_runners(
    tmp_path: Path,
) -> None:
    """Non-%PDF- Dominion CSV .pdf members ingest symmetrically across all CVR runners."""
    dom_bytes = _dominion_4row_csv_bytes("5.19.7.5")
    real_pdf = b"%PDF-1.7\nPrecinct,Mayor\nP1,Alice\n"
    plain_non_dom = b"Hello election guide\nNot a cast vote record\n"
    expected = {("Question 1", "Yes"): 1, ("Question 1", "No"): 2}

    assert is_real_pdf_bytes(real_pdf) is True
    assert is_real_pdf_bytes(gzip.compress(real_pdf)) is True
    assert is_real_pdf_bytes(dom_bytes) is False
    assert is_real_pdf_bytes(gzip.compress(dom_bytes)) is False

    members = {
        "cast.pdf": dom_bytes,
        "document.pdf": real_pdf,
        "guide.pdf": plain_non_dom,
    }
    zip_data = _zip_bytes(members)
    zip_path = tmp_path / "disguised.zip"
    zip_path.write_bytes(zip_data)
    tar_path = _write_tar(tmp_path / "disguised.tar.gz", members)

    # 1. cvr_canonical.aggregate_cvr_zip_bytes
    df_canon = aggregate_cvr_zip_bytes(
        zip_data, source_r2_key="raw/disguised.zip", vendor_format="ess_cvr_csv"
    )
    assert _vote_map(df_canon) == expected

    # 2. archive_unpacker.parse_cvr_zip + classify_empty_cvr_zip_reason
    df_unpack = parse_cvr_zip(
        zip_path,
        source_r2_key="raw/disguised.zip",
        source_sha256=_sha256(zip_data),
        state_abbr="OR",
        cycle=2024,
    )
    assert _vote_map(df_unpack) == expected
    summary_plus_real_pdf = _write_zip(
        tmp_path / "summary_real_pdf.zip",
        {
            "document.pdf": real_pdf,
            "ElectionSummaryReport.csv": b"Contest,Votes\nMayor,100\n",
        },
    )
    assert classify_empty_cvr_zip_reason(summary_plus_real_pdf) == "non_cvr_summary_zip"
    summary_plus_disguised = _write_zip(
        tmp_path / "summary_disguised_pdf.zip",
        {
            "cast.pdf": dom_bytes,
            "ElectionSummaryReport.csv": b"Contest,Votes\nMayor,100\n",
        },
    )
    assert classify_empty_cvr_zip_reason(summary_plus_disguised) == "empty_cvr_zip"

    # 3. normalize_r2_chunked._stream_cvr_zip_path
    df_chunk_zip = _stream_cvr_zip_path(
        zip_path,
        source_r2_key="raw/disguised.zip",
        source_sha256=_sha256(zip_data),
        source_trust="official_or_primary",
        tmp_root=tmp_path,
        jurisdiction_name="OR",
    )
    assert _vote_map(df_chunk_zip) == expected

    # 4. normalize_r2_chunked._stream_cvr_tar_path
    df_chunk_tar = _stream_cvr_tar_path(
        tar_path,
        source_r2_key="raw/disguised.tar.gz",
        source_sha256=_sha256(tar_path.read_bytes()),
        source_trust="official_or_primary",
        tmp_root=tmp_path,
        jurisdiction_name="OR",
    )
    assert _vote_map(df_chunk_tar) == expected

    # 5. normalize_r2_private_enclave._parse_private_cvr_zip
    df_priv = _parse_private_cvr_zip(
        zip_path,
        source_r2_key="raw/private/disguised.zip",
        source_sha256=_sha256(zip_data),
        state_abbr="OR",
        cycle=2024,
        source_trust="official_or_primary",
        tmp_root=tmp_path,
    )
    assert _vote_map(df_priv) == expected


def test_bounded_member_reads_refuse_bombs_across_all_cli_runners(tmp_path: Path) -> None:
    """Planted decompression-cap negative controls across all 4 CLI runner modules."""
    big_xml = (
        b'<Cvr><Contest Name="Mayor">'
        + b'<Option Name="Alice" Value="1"/>' * 20
        + b"</Contest></Cvr>"
    )
    xml_gz_bomb = gzip.compress(big_xml)
    assert len(xml_gz_bomb) < 160 < len(big_xml)

    # 1. normalize_r2_chunked._stream_cvr_zip_path (gzip bomb + declared cap)
    chunk_zip = _write_zip(tmp_path / "chunk_bomb.zip", {"ballot.xml.gz": xml_gz_bomb})
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _stream_cvr_zip_path(
            chunk_zip,
            source_r2_key="raw/chunk_bomb.zip",
            source_sha256="b" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            budget=ZipMemberBudget(remaining=256, member_limit=200, raise_unsafe=True),
        )

    # 2. normalize_r2_chunked._stream_cvr_tar_path (gzip bomb inside tar)
    chunk_tar = _write_tar(tmp_path / "chunk_bomb.tar.gz", {"ballot.xml.gz": xml_gz_bomb})
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _stream_cvr_tar_path(
            chunk_tar,
            source_r2_key="raw/chunk_bomb.tar.gz",
            source_sha256="c" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            max_total_bytes=4096,
            max_member_bytes=200,
        )

    # 3. normalize_r2_private_enclave._parse_private_cvr_zip (manifest & XML cap)
    priv_zip = _write_zip(
        tmp_path / "priv_bomb.zip",
        {
            "ContestManifest.json": json.dumps(
                {"List": [{"Id": 1, "Description": "M" * 400}]}
            ).encode(),
            "ballot.xml.gz": xml_gz_bomb,
        },
    )
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _parse_private_cvr_zip(
            priv_zip,
            source_r2_key="raw/priv_bomb.zip",
            source_sha256="d" * 64,
            state_abbr="TX",
            cycle=2024,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            budget=ZipMemberBudget(remaining=256, member_limit=200, raise_unsafe=True),
        )

    # 4. normalize_r2_json_and_rescues._read_rescued_tabular_file (ZIP member cap)
    rescue_zip = _write_zip(
        tmp_path / "rescue_bomb.zip",
        {"table.csv": b"county,votes\n" + b"Adams,10\n" * 60},
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        _read_rescued_tabular_file(
            rescue_zip,
            r2_key="raw/rescue_bomb.zip",
            sha256="e" * 64,
            source_group="rescue",
            source_trust="official_or_primary",
            detected_format="zip",
            delimiter=",",
            header_row_index=0,
            encoding="utf-8",
            max_member_bytes=128,
            max_total_bytes=256,
        )

    # 5. _runner_common.sniff_cvr_zip_vendor_format: honest oversized nested ZIP skips cleanly,
    #    while path-traversal nested ZIP, gzipped ZIP bomb, and understated stream fail closed.
    inner_zip = _zip_bytes({"CvrExport.json": b'{"Sessions": []}' + b" " * 400})
    outer_honest = _zip_bytes({"nested.zip": inner_zip})
    assert sniff_cvr_zip_vendor_format(outer_honest, max_nested_bytes=100) == "ess_cvr_csv"

    outer_traversal = _zip_bytes({"../nested.zip": inner_zip})
    with pytest.raises(UnsafeElectionMember, match="Unsafe archive member path"):
        sniff_cvr_zip_vendor_format(outer_traversal, max_nested_bytes=len(inner_zip) + 64)

    gz_zip_bomb = gzip.compress(outer_honest)
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        sniff_cvr_zip_vendor_format(gz_zip_bomb, max_zip_gz_bytes=64)

    class _UnderstatedStreamZip(zipfile.ZipFile):
        def open(self, *args, **kwargs):
            return io.BytesIO(b"x" * 200)

    tiny_zip = _zip_bytes({"nested.zip": b"ok"})
    with _UnderstatedStreamZip(io.BytesIO(tiny_zip)) as fake_zf:
        with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
            read_bounded_zip_member(
                fake_zf, "nested.zip", limit=32, decompress=False, raise_unsafe=True
            )


@pytest.mark.parametrize(
    "payload,expected",
    [
        (b'<Cvr xmlns="http://tempuri.org/CVRDesign.xsd"><Contest/></Cvr>', True),
        (b'<h:Cvr xmlns:h="urn:hart"><h:Contest/></h:Cvr>', True),
        (b"<cvr><Contest/></cvr>", True),
        (b"<CVR><Contest/></CVR>", True),
        (b'<ns0:CastVoteRecord xmlns:ns0="urn:nist"/>', True),
        (b"<CastVoteRecordReport><CVR/></CastVoteRecordReport>", True),
        (b"<HartCVR><Contest/></HartCVR>", True),
        ('<Cvr xmlns="urn:hart"><Contest/></Cvr>'.encode("utf-16"), True),
        (b"<CvrSummary><Count>5</Count></CvrSummary>", False),
        (b"<Metadata><Title>Election</Title></Metadata>", False),
        (b"<!-- mentions <Cvr> tag --><Other/>", False),
        (b"<?xml-stylesheet <Cvr> ?><Other/>", False),
        (b'<!-- intro --><Cvr xmlns="urn:hart"><Contest/></Cvr>', True),
        (b"", False),
    ],
)
def test_hart_or_nist_cvr_xml_head_detection(payload: bytes, expected: bool) -> None:
    assert is_hart_or_nist_cvr_xml_head(payload) is expected


def test_private_enclave_handle_member_ingests_hart_ns_and_default_xmlns_cvr(
    tmp_path: Path,
) -> None:
    """Section-4 _handle_member ingests standard Hart <Cvr xmlns=...> and <h:Cvr> XML."""
    hart_default_ns = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<Cvr xmlns="http://tempuri.org/CVRDesign.xsd">'
        b"<PrecinctSplit><Name>P01</Name></PrecinctSplit>"
        b"<Contests><Contest><Name>Mayor</Name>"
        b"<Options><Option><Name>Alice</Name><Value>1</Value></Option></Options>"
        b"</Contest></Contests></Cvr>"
    )
    hart_prefixed_ns = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<h:Cvr xmlns:h="urn:hart">'
        b"<h:PrecinctSplit><h:Name>P01</h:Name></h:PrecinctSplit>"
        b"<h:Contests><h:Contest><h:Name>Mayor</h:Name>"
        b"<h:Options><h:Option><h:Name>Bob</h:Name><h:Value>1</h:Value></h:Option></h:Options>"
        b"</h:Contest></h:Contests></h:Cvr>"
    )
    tar_path = _write_tar(
        tmp_path / "tx_audit_bundle.tar.gz",
        {"b1.xml": hart_default_ns, "b2.xml": hart_prefixed_ns},
    )
    raw_sha = _sha256(tar_path.read_bytes())
    tmp_root = tmp_path / "tmp"
    stage_dir = tmp_path / "stage"
    tmp_root.mkdir()
    stage_dir.mkdir()

    arts, _, _ = _process_private_archive(
        tar_path,
        source_r2_key="raw/tx/tx_audit_bundle.tar.gz",
        source_sha256=raw_sha,
        slug="tx_audit_bundle",
        source_group="tx_audit",
        source_trust="official_or_primary",
        source_urls=["r2://dad-spicygov-raw/raw/tx/tx_audit_bundle.tar.gz"],
        raw_sha256={"raw/tx/tx_audit_bundle.tar.gz": raw_sha},
        is_chunked=False,
        tmp_root=tmp_root,
        stage_dir=stage_dir,
        client=None,
        upload=False,
        keep_local=True,
        max_pdf_pages=10,
        min_free_gib=0.1,
        duckdb_csv_threshold_bytes=0,
    )
    cvr_arts = [a for a in arts if a["family"] == "cvr_canonical"]
    assert len(cvr_arts) == 1
    out_pq = (
        stage_dir
        / "silver_private"
        / "v1"
        / "cvr_canonical"
        / Path(cvr_arts[0]["silver_r2_key"]).name
    )
    df = pd.read_parquet(out_pq)
    assert _vote_map(df) == {("Mayor", "Alice"): 1, ("Mayor", "Bob"): 1}


@pytest.mark.parametrize(
    "xxe_xml",
    [
        b'<!DOCTYPE Cvr [<!ENTITY name "injected">]><Cvr>&name;</Cvr>',
        b'<!DOCTYPE h:Cvr [<!ENTITY name "injected">]><h:Cvr xmlns:h="urn:hart">&name;</h:Cvr>',
    ],
)
def test_xxe_unsafe_election_xml_propagates_across_chunked_and_private_enclave(
    tmp_path: Path, xxe_xml: bytes
) -> None:
    """Planted XXE XML alongside valid ballots never silently skips in any runner."""
    good_xml = b'<Cvr><Contest Name="Mayor"><Option Name="Alice" Value="1"/></Contest></Cvr>'
    nested_zip = _write_zip(
        tmp_path / "xxe_nested.zip",
        {
            "good.xml": good_xml,
            "inner.zip": _zip_bytes({"ballot.xml": xxe_xml}),
        },
    )
    xxe_tar = _write_tar(
        tmp_path / "xxe_bundle.tar.gz",
        {"good.xml": good_xml, "evil.xml": xxe_xml},
    )

    # 1. Private enclave direct CVR ZIP (nested)
    with pytest.raises(UnsafeElectionXML, match="unsafe_xml_entity_or_doctype_blocked"):
        _parse_private_cvr_zip(
            nested_zip,
            source_r2_key="raw/private/xxe_nested.zip",
            source_sha256="f" * 64,
            state_abbr="TX",
            cycle=2024,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
        )

    # 2. Private enclave Section-4 _handle_member archive path
    tmp_root = tmp_path / "priv_tmp"
    stage_dir = tmp_path / "priv_stage"
    tmp_root.mkdir(exist_ok=True)
    stage_dir.mkdir(exist_ok=True)
    tar_sha = _sha256(xxe_tar.read_bytes())
    with pytest.raises(UnsafeElectionXML, match="unsafe_xml_entity_or_doctype_blocked"):
        _process_private_archive(
            xxe_tar,
            source_r2_key="raw/tx/xxe_bundle.tar.gz",
            source_sha256=tar_sha,
            slug="xxe_bundle",
            source_group="tx_audit",
            source_trust="official_or_primary",
            source_urls=["r2://dad-spicygov-raw/raw/tx/xxe_bundle.tar.gz"],
            raw_sha256={"raw/tx/xxe_bundle.tar.gz": tar_sha},
            is_chunked=False,
            tmp_root=tmp_root,
            stage_dir=stage_dir,
            client=None,
            upload=False,
            keep_local=True,
            max_pdf_pages=10,
            min_free_gib=0.1,
            duckdb_csv_threshold_bytes=0,
        )

    # 3. Chunked ZIP runner (nested)
    with pytest.raises(UnsafeElectionXML, match="unsafe_xml_entity_or_doctype_blocked"):
        _stream_cvr_zip_path(
            nested_zip,
            source_r2_key="raw/chunk/xxe_nested.zip",
            source_sha256="f" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            jurisdiction_name="TX",
        )

    # 4. Chunked TAR runner
    with pytest.raises(UnsafeElectionXML, match="unsafe_xml_entity_or_doctype_blocked"):
        _stream_cvr_tar_path(
            xxe_tar,
            source_r2_key="raw/chunk/xxe_bundle.tar.gz",
            source_sha256=tar_sha,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            jurisdiction_name="TX",
        )


def test_standalone_disguised_pdf_pii_and_require_dominion_guards(tmp_path: Path) -> None:
    """P0-1: Standalone non-PDF .pdf blocks voter PII and enforces require_dominion."""
    pii_pdf = tmp_path / "voter_list.pdf"
    pii_pdf.write_bytes(b"VoterName,SSN,Precinct,Mayor\nAlice,123-45-6789,P1,Bob\n")
    with pytest.raises(ValueError, match="pii_columns_in_cvr"):
        _parse_cvr_file_path(
            pii_pdf,
            declared_name="voter_list.pdf",
            source_r2_key="raw/chunk/voter_list.pdf",
            source_sha256="1" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            jurisdiction_name="OR",
        )

    # Non-Dominion flat CSV with .pdf suffix must not be parsed as CVR when disguised as .pdf.
    non_dom_pdf = tmp_path / "flat_summary.pdf"
    non_dom_pdf.write_bytes(b"Cast Vote Record,Precinct,Mayor\n1,P1,Alice\n2,P1,Bob\n")
    df_flat = _parse_cvr_file_path(
        non_dom_pdf,
        declared_name="flat_summary.pdf",
        source_r2_key="raw/chunk/flat_summary.pdf",
        source_sha256="2" * 64,
        source_trust="official_or_primary",
        tmp_root=tmp_path,
        jurisdiction_name="OR",
    )
    assert df_flat.empty

    # Legitimate standalone disguised Dominion 4-row CSV with .pdf suffix ingests cleanly.
    dom_pdf = tmp_path / "dominion_export.pdf"
    dom_pdf.write_bytes(_dominion_4row_csv_bytes("5.19.7.5"))
    df_dom = _parse_cvr_file_path(
        dom_pdf,
        declared_name="dominion_export.pdf",
        source_r2_key="raw/chunk/dominion_export.pdf",
        source_sha256="3" * 64,
        source_trust="official_or_primary",
        tmp_root=tmp_path,
        jurisdiction_name="OR",
    )
    assert _vote_map(df_dom) == {("Question 1", "Yes"): 1, ("Question 1", "No"): 2}


def test_large_bzip2_pdf_and_bom_prefixed_pdf_sniff_as_real_pdf(tmp_path: Path) -> None:
    """P1-1: >10 KiB .pdf.bz2 blocks and BOM/whitespace-prefixed PDFs sniff as real PDFs."""
    # High-entropy body ensures compressed bzip2 stream is >10 KiB (>1 KiB first chunk).
    body = b"".join(hashlib.sha256(f"page-{i}".encode()).digest() for i in range(600))
    raw_pdf = b"%PDF-1.7\n" + body + b"\n%%EOF\n"
    bz_pdf = bz2.compress(raw_pdf)
    assert len(bz_pdf) > 10 * 1024

    bz_path = tmp_path / "official_report.pdf.bz2"
    bz_path.write_bytes(bz_pdf)
    assert is_real_pdf_path(bz_path) is True
    assert is_real_pdf_bytes(bz_pdf) is True
    assert _magic_sniff_kind(bz_path, declared_name="official_report.pdf.bz2") == "pdf"

    bom_pdf_path = tmp_path / "bom_report.pdf"
    bom_pdf_path.write_bytes(b"\xef\xbb\xbf   %PDF-1.7\n%%EOF\n")
    assert is_real_pdf_path(bom_pdf_path) is True
    assert _magic_sniff_kind(bom_pdf_path, declared_name="bom_report.pdf") == "pdf"

    zip_path = _write_zip(tmp_path / "bz_pdf.zip", {"official_report.pdf.bz2": bz_pdf})
    with zipfile.ZipFile(zip_path, "r") as zf:
        assert is_real_pdf_zip_member(zf, "official_report.pdf.bz2") is True


def test_zip_budget_traversal_and_private_csv_budget_negative_controls(tmp_path: Path) -> None:
    """P1-2: Traversal in reserve() and CSV/OOXML budget caps fail closed across runners."""
    # 1. ../escape.zip inside _parse_private_cvr_zip fails closed on traversal.
    esc_priv = _write_zip(
        tmp_path / "esc_priv.zip",
        {"../escape.zip": _zip_bytes({"ballot.xml": b"<Cvr/>"})},
    )
    with pytest.raises(UnsafeElectionMember, match="Unsafe archive member path"):
        _parse_private_cvr_zip(
            esc_priv,
            source_r2_key="raw/priv/esc_priv.zip",
            source_sha256="4" * 64,
            state_abbr="TX",
            cycle=2024,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
        )

    # 2. ../escape.xlsx inside _stream_cvr_zip_path fails closed on traversal.
    esc_xlsx = _write_zip(
        tmp_path / "esc_xlsx.zip",
        {"../escape.xlsx": _minimal_xlsx_bytes()},
    )
    with pytest.raises(UnsafeElectionMember, match="Unsafe archive member path"):
        _stream_cvr_zip_path(
            esc_xlsx,
            source_r2_key="raw/chunk/esc_xlsx.zip",
            source_sha256="5" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            jurisdiction_name="TX",
        )

    # 3. CSV member exceeding ZipMemberBudget inside _parse_private_cvr_zip fails closed.
    big_csv = b"Cast Vote Record,Precinct,Mayor\n" + b"1,P1,Alice\n" * 40
    priv_csv_zip = _write_zip(tmp_path / "priv_csv.zip", {"ballots.csv": big_csv})
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _parse_private_cvr_zip(
            priv_csv_zip,
            source_r2_key="raw/priv/priv_csv.zip",
            source_sha256="6" * 64,
            state_abbr="TX",
            cycle=2024,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            budget=ZipMemberBudget(remaining=128, member_limit=128, raise_unsafe=True),
        )

    # 4. OOXML .xlsx zip bomb inside _parse_private_cvr_zip fails closed before Calamine.
    priv_xlsx_bomb = _write_zip(
        tmp_path / "priv_xlsx_bomb.zip",
        {"ballots.xlsx": _minimal_xlsx_bytes(pad_bytes=20_000)},
    )
    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _parse_private_cvr_zip(
            priv_xlsx_bomb,
            source_r2_key="raw/priv/priv_xlsx_bomb.zip",
            source_sha256="7" * 64,
            state_abbr="TX",
            cycle=2024,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            budget=ZipMemberBudget(remaining=8192, member_limit=4096, raise_unsafe=True),
        )


def test_non_file_tar_member_is_charged_against_tar_budget(tmp_path: Path) -> None:
    """P1-3: Non-file tar members cannot bypass TarArchiveBudget or member-name validation."""
    tar_path = tmp_path / "nonfile_bomb.tar.gz"
    csv_body = b"precinct,office,votes\n001,Mayor,10\n"
    with tarfile.open(tar_path, "w:gz") as tf:
        non_file = tarfile.TarInfo(name="opaque_blob")
        non_file.type = b"A"
        non_file.size = 204_800
        tf.addfile(non_file, io.BytesIO(b"\x00" * 204_800))
        good = tarfile.TarInfo(name="good.csv")
        good.size = len(csv_body)
        tf.addfile(good, io.BytesIO(csv_body))

    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        stream_tar_csv_bundle(
            tar_path,
            source_r2_key="raw/nonfile_bomb.tar.gz",
            max_total_bytes=64 * 1024,
        )

    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        unpack_openelections_tar_bundle(
            tar_path,
            source_r2_key="raw/nonfile_bomb.tar.gz",
            max_total_bytes=64 * 1024,
        )

    with pytest.raises(UnsafeElectionMember, match="zip_member_size_exceeded"):
        _stream_cvr_tar_path(
            tar_path,
            source_r2_key="raw/nonfile_bomb.tar.gz",
            source_sha256="7" * 64,
            source_trust="official_or_primary",
            tmp_root=tmp_path,
            max_total_bytes=64 * 1024,
        )
