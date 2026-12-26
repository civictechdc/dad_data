"""Wave 5 wiring tests for ``normalize_r2_chunked.py`` and ``normalize_r2_private_enclave.py``.

Covers:
1. Per-member ZIP corruption rescue (Miami-Dade zeroed prefix + bad-CRC member) with
   ``skipped_members_by_reason["corrupt_zip_member"]`` and ``source_gaps``
   (``corrupt_member_skipped``) in Parquet receipts & archive completion manifests, plus
   fail-closed negative controls when 0 members succeed or Central Directory is corrupt.
2. LA VSAP ``ca/pre2024__los_angeles__la.csv.gz`` sibling ``CandidateCodes.csv.gz`` download,
   codebook join, and sibling provenance in ``raw_sha256`` + ``source_urls``.
3. S1 ``RemapDirective`` admission & provenance (``remapped_from_r2_key``, ``remap_reason``)
   across chunked normalization while unremapped duplicates & manual gates remain fail-closed.
4. NC ``provisional_*.txt(.gz)`` (UTF-16LE BOM / BOM-less with ``\\t\\x00\\t`` SQL Server NULLs)
   and ``absentee_20241105.zip`` / ``absentee_20261103.zip`` (UTF-8 prefix -> deep ``cp1252``
   streaming transcode past 256 KiB and past 2 MiB probe window) into Ring-P
   ``silver_private/v1/`` with ``bad_rows == 0``, ``enclave_classification``, and complete
   ``silver_receipt.v2`` provenance.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
from typing import Any
import zipfile

import openpyxl
import pandas as pd

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli._runner_common import archive_completion_manifest_path
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_chunked import (
    archive_slug,
    group_and_filter_chunked_archives,
    run_chunked_normalization,
)
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    ENCLAVE_CLASSIFICATION,
    PRIVATE_SILVER_PREFIX,
    run_private_enclave_normalization,
)
from r2_silver_intake.common import verify_parquet_receipt
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS


class _FakeR2Client:
    """In-memory R2 client double tracking downloads and enforcing leak checks."""

    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = dict(blobs)
        self.download_calls: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.download_calls.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        assert_no_private_leaks(payload, label=key)
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


def _split_into_part_records(
    base_key: str,
    payload: bytes,
    n_parts: int,
    *,
    license_class: str = "open_academic_civic",
    quarantine_reason: str = "",
    route: str = "skip_ballot_image_parts",
    source_group: str = "votedatabase_cvr_mirror",
    source_trust: str = "unverified_third_party_mirror",
) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    step = max(1, (len(payload) + n_parts - 1) // n_parts)
    chunks = [payload[i : i + step] for i in range(0, len(payload), step)]
    while len(chunks) < n_parts:
        chunks.append(b"")
    if len(chunks) > n_parts:
        chunks[n_parts - 1] = b"".join(chunks[n_parts - 1 :])
        chunks = chunks[:n_parts]

    rows: list[dict[str, Any]] = []
    blobs: dict[str, bytes] = {}
    for idx, chunk in enumerate(chunks):
        rk = f"{base_key}.part{idx:03d}"
        blobs[rk] = chunk
        rows.append(
            {
                "r2_key": rk,
                "sha256": hashlib.sha256(chunk).hexdigest(),
                "stored_bytes": len(chunk),
                "license_class": license_class,
                "quarantine_reason": quarantine_reason,
                "route": route,
                "source_group": source_group,
                "source_trust": source_trust,
                "vendor_hint": "",
            }
        )
    return rows, blobs


def _make_ess_cvr_xlsx_bytes(rows: list[list[Any]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "CVR"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_miami_dade_zeroed_prefix_zip() -> bytes:
    """Build a 3-shard .xlsx CVR ZIP whose member #1 at offset 0 is zeroed out."""
    header = ["Cast Vote Record", "Precinct", "Ballot Style", "President", "US House FL-27"]
    m1_rows = [header] + [[i + 1, "P001", "BS1", "Candidate A", "House X"] for i in range(120)]
    m2_rows = [header] + [
        [1000 + i, "P002", "BS1", "Candidate A" if i < 15 else "Candidate B", "House Y"]
        for i in range(25)
    ]
    m3_rows = [header] + [[2000 + i, "P003", "BS2", "Candidate B", "House X"] for i in range(10)]
    m1_bytes = _make_ess_cvr_xlsx_bytes(m1_rows)
    m2_bytes = _make_ess_cvr_xlsx_bytes(m2_rows)
    m3_bytes = _make_ess_cvr_xlsx_bytes(m3_rows)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("2020 General Election - CVR - 1.xlsx", m1_bytes)
        zf.writestr("2020 General Election - CVR - 2.xlsx", m2_bytes)
        zf.writestr("2020 General Election - CVR - 3.xlsx", m3_bytes)
        info2 = zf.getinfo("2020 General Election - CVR - 2.xlsx")
        m2_offset = info2.header_offset

    # Zero out ONLY member #1 (strictly before member #2's local header offset),
    # mirroring Miami-Dade .part000 bytes 0..1,146,879 = 0x00 with intact EOCD & CD!
    raw = bytearray(buf.getvalue())
    assert m2_offset > 512
    raw[:m2_offset] = b"\x00" * m2_offset
    return bytes(raw)


def test_miami_dade_corrupt_member1_zeroed_prefix_rescue_and_fail_closed_controls(
    tmp_path: Path,
) -> None:
    """Zeroed-prefix Miami-Dade ZIP rescues intact members #2..#3 with gap & skip receipts."""
    base_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/"
        "pre2024__miami_dade__11032020_General_Election_-_CVR_Report.zip"
    )
    zip_bytes = _build_miami_dade_zeroed_prefix_zip()
    assert zip_bytes[:4] == b"\x00\x00\x00\x00"

    rows, blobs = _split_into_part_records(base_key, zip_bytes, n_parts=3)
    client = _FakeR2Client(blobs)

    stage = tmp_path / "stage_ok"
    catalog = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["cvr"],
        min_free_gib=0.1,
        keep_local=True,
    )

    assert catalog["summary"]["processed_archives"] == 1
    assert catalog["summary"]["failed_archives"] == 0
    assert catalog["summary"]["skipped_members_by_reason"] == {"corrupt_zip_member": 1}

    rep = catalog["archives"][0]
    assert rep["status"] == "processed"
    assert rep["processed_members"] == 2
    assert rep["skipped_members"] == 1
    assert rep["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    assert len(rep["source_gaps"]) == 1
    assert rep["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"
    assert rep["source_gaps"][0]["member"] == "2020 General Election - CVR - 1.xlsx"
    assert rep["source_gaps"][0]["expected_count"] == 3
    assert rep["source_gaps"][0]["observed_count"] == 2

    cvr_pqs = list((stage / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(cvr_pqs) == 1
    df = pd.read_parquet(cvr_pqs[0])
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    # Member #2 has 25 ballots * 2 contests = 50 votes; Member #3 has 10 * 2 = 20 votes -> 70 total.
    assert int(df["votes"].sum()) == 70
    assert set(df["precinct_name"]) == {"P002", "P003"}
    assert (~df["reconciled_vs_official"]).all()

    rec = verify_parquet_receipt(cvr_pqs[0])
    assert rec["extra_meta"]["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    gaps = rec["extra_meta"]["source_gaps"]
    assert len(gaps) == 1
    assert gaps[0]["gap_reason"] == "corrupt_member_skipped"
    assert gaps[0]["source_r2_key"] == base_key

    # Completion manifest also records skipped_members_by_reason + source_gaps!
    manifest_path = archive_completion_manifest_path(stage, archive_slug(base_key))
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    assert manifest["extra_meta"]["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"

    audit = audit_silver_directory(
        stage / "silver" / "v1",
        visibility="public",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"

    # Negative control 1: ALL members corrupt (0 intact members) -> MUST fail closed!
    all_bad_buf = io.BytesIO()
    with zipfile.ZipFile(all_bad_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "only_shard.xlsx",
            _make_ess_cvr_xlsx_bytes([["Cast Vote Record", "Race"], [1, "A"]]),
        )
    all_bad = bytearray(all_bad_buf.getvalue())
    all_bad[:32] = b"\x00" * 32
    bad_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/all_bad_cvr.zip"
    bad_rows, bad_blobs = _split_into_part_records(bad_key, bytes(all_bad), n_parts=2)
    cat_all_bad = run_chunked_normalization(
        bad_rows,
        client=_FakeR2Client(bad_blobs),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_all_bad",
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert cat_all_bad["summary"]["processed_archives"] == 0
    assert cat_all_bad["summary"]["failed_archives"] == 1
    assert "BadZipFile" in cat_all_bad["archives"][0]["error"]

    # Negative control 2: Central Directory itself corrupt -> MUST fail closed!
    cd_bad = bytearray(zip_bytes)
    cd_bad[-64:] = b"\x00" * 64
    cd_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/corrupt_cd_cvr.zip"
    cd_rows, cd_blobs = _split_into_part_records(cd_key, bytes(cd_bad), n_parts=2)
    cat_cd_bad = run_chunked_normalization(
        cd_rows,
        client=_FakeR2Client(cd_blobs),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_cd_bad",
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert cat_cd_bad["summary"]["processed_archives"] == 0
    assert cat_cd_bad["summary"]["failed_archives"] == 1
    assert "BadZipFile" in cat_cd_bad["archives"][0]["error"]


def test_bad_crc_member_skip_in_cvr_and_mixed_zip(tmp_path: Path) -> None:
    """Flip compressed bytes inside member #1 (CRC/zlib error) while preserving member #2."""
    header = ["Cast Vote Record", "Precinct", "Ballot Style", "Mayor"]
    m1 = _make_ess_cvr_xlsx_bytes([header, [1, "P1", "BS1", "Alice"], [2, "P1", "BS1", "Bob"]])
    m2 = _make_ess_cvr_xlsx_bytes([header, [3, "P2", "BS1", "Alice"], [4, "P2", "BS1", "Alice"]])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("bad_crc_shard_1.xlsx", m1)
        zf.writestr("good_shard_2.xlsx", m2)
        info1 = zf.getinfo("bad_crc_shard_1.xlsx")
        info2 = zf.getinfo("good_shard_2.xlsx")
        # Flip bytes strictly inside member #1's stored payload (triggers BadZipFile CRC mismatch)
        payload1_start = info1.header_offset + 30 + len(info1.filename.encode("utf-8"))
        payload1_end = info2.header_offset

    raw = bytearray(buf.getvalue())
    assert payload1_end > payload1_start + 16
    for pos in range(payload1_start + 4, payload1_start + 12):
        raw[pos] ^= 0xFF

    base_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/crc_test_cvr.zip"
    rows, blobs = _split_into_part_records(base_key, bytes(raw), n_parts=2)
    stage = tmp_path / "stage_crc"
    catalog = run_chunked_normalization(
        rows,
        client=_FakeR2Client(blobs),  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert catalog["summary"]["processed_archives"] == 1
    assert catalog["archives"][0]["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    assert catalog["archives"][0]["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"
    pqs = list((stage / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(pqs) == 1
    df = pd.read_parquet(pqs[0])
    assert int(df["votes"].sum()) == 2
    assert set(df["precinct_name"]) == {"P2"}

    # Also verify mixed `other` ZIP skips bad-CRC member #1 and preserves intact CSV member #2!
    mix_buf = io.BytesIO()
    with zipfile.ZipFile(mix_buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("corrupt_part.csv", "county,votes\nWake,100\nDurham,200\n" * 4)
        zf.writestr("intact_part.csv", "county,votes\nMecklenburg,300\nOrange,150\n")
        mi1 = zf.getinfo("corrupt_part.csv")
        mi2 = zf.getinfo("intact_part.csv")
        p1_start = mi1.header_offset + 30 + len(mi1.filename.encode("utf-8"))
        p1_end = mi2.header_offset
    mix_raw = bytearray(mix_buf.getvalue())
    assert p1_end > p1_start + 8
    for pos in range(p1_start + 2, p1_start + 6):
        mix_raw[pos] ^= 0xFF

    mix_key = "raw/fetched-tier-bc/other/dallas_pehca_crc_test.zip"
    mix_rows, mix_blobs = _split_into_part_records(
        mix_key, bytes(mix_raw), n_parts=2, source_group="other_mixed"
    )
    mix_stage = tmp_path / "stage_mix_crc"
    mix_cat = run_chunked_normalization(
        mix_rows,
        client=_FakeR2Client(mix_blobs),  # type: ignore[arg-type]
        stage_dir=mix_stage,
        categories=["other"],
        min_free_gib=0.1,
    )
    assert mix_cat["summary"]["processed_archives"] == 1
    assert mix_cat["archives"][0]["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    assert mix_cat["archives"][0]["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"
    mix_pqs = list((mix_stage / "silver" / "v1" / "tabular").glob("chunk_other_*.parquet"))
    assert len(mix_pqs) == 1
    mix_df = pd.read_parquet(mix_pqs[0])
    assert set(mix_df["county"]) == {"Mecklenburg", "Orange"}
    mix_rec = verify_parquet_receipt(mix_pqs[0])
    assert mix_rec["extra_meta"]["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"


def test_la_vsap_codebook_download_join_and_sibling_provenance(tmp_path: Path) -> None:
    """LA VSAP downloads sibling CandidateCodes.csv.gz, decodes CVR, and stamps provenance."""
    la_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz"
    cb_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__CandidateCodes.csv.gz"
    )
    codebook_csv = (
        "code,name,name\n"
        "1001,President,Alice Smith\n"
        "1002,President,Bob Jones\n"
        "2001,Measure J,Yes\n"
        "2002,Measure J,No\n"
    ).encode("utf-8")
    cb_gz = gzip.compress(codebook_csv)
    cb_sha = hashlib.sha256(cb_gz).hexdigest()

    la_csv = (
        "BoxNumber,Precinct,BallotType,Race1,Race2\n"
        "BOX-01,PCT-100,VBM,1001,2001\n"
        "BOX-01,PCT-100,VBM,1001,2002\n"
        "BOX-02,PCT-200,INPERSON,1002,2001\n"
    ).encode("utf-8")
    la_gz = gzip.compress(la_csv)

    # Test 1: chunked .part000..part001 path (even if catalog still carries UNMAPPED_VSAP_CODEBOOK!)
    rows, blobs = _split_into_part_records(
        la_key,
        la_gz,
        n_parts=2,
        quarantine_reason="UNMAPPED_VSAP_CODEBOOK",
        route="quarantine_defer_vsap_parser",
    )
    blobs[cb_key] = cb_gz
    client = _FakeR2Client(blobs)

    stage_chunked = tmp_path / "stage_la_chunked"
    catalog = run_chunked_normalization(
        rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=stage_chunked,
        bucket="dad-spicygov-raw",
        categories=["cvr"],
        min_free_gib=0.1,
    )

    assert catalog["summary"]["processed_archives"] == 1
    assert catalog["summary"]["failed_archives"] == 0
    assert cb_key in client.download_calls

    cvr_pqs = list((stage_chunked / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(cvr_pqs) == 1
    df = pd.read_parquet(cvr_pqs[0])
    assert list(df.columns) == list(CVR_CANONICAL_COLUMNS)
    assert "BoxNumber" not in set(df["contest_name"])
    assert set(df["contest_name"]) == {"President", "Measure J"}
    assert set(df["selection_name"]) == {"Alice Smith", "Bob Jones", "Yes", "No"}
    assert set(df["vendor_format"]) == {"la_vsap_cvr"}
    assert int(df["votes"].sum()) == 6

    rec = verify_parquet_receipt(cvr_pqs[0])
    assert rec["raw_sha256"][cb_key] == cb_sha
    assert f"r2://dad-spicygov-raw/{cb_key}" in rec["source_urls"]
    assert rec["extra_meta"]["la_vsap_codebook_r2_key"] == cb_key
    assert rec["extra_meta"]["la_vsap_codebook_sha256"] == cb_sha

    audit = audit_silver_directory(
        stage_chunked / "silver" / "v1",
        visibility="public",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"

    # Test 2: single-file (non-.partNNN) LA VSAP row passed with --r2-keys-file allowlist!
    single_row = {
        "r2_key": la_key,
        "sha256": hashlib.sha256(la_gz).hexdigest(),
        "stored_bytes": len(la_gz),
        "license_class": "open_academic_civic",
        "quarantine_reason": "UNMAPPED_VSAP_CODEBOOK",
        "route": "quarantine_defer_vsap_parser",
        "source_group": "votedatabase_cvr_mirror",
        "source_trust": "unverified_third_party_mirror",
        "vendor_hint": "",
    }
    single_client = _FakeR2Client({la_key: la_gz, cb_key: cb_gz})
    stage_single = tmp_path / "stage_la_single"
    cat_single = run_chunked_normalization(
        [single_row],
        client=single_client,  # type: ignore[arg-type]
        stage_dir=stage_single,
        bucket="dad-spicygov-raw",
        categories=["cvr"],
        allowed_r2_keys=frozenset({la_key}),
        min_free_gib=0.1,
    )
    assert cat_single["summary"]["processed_archives"] == 1
    assert cb_key in single_client.download_calls


def test_s1_remap_directive_admitted_and_unremapped_controls_blocked(tmp_path: Path) -> None:
    """S1 remaps emit complete provenance while duplicates & manual gates stay blocked."""
    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    oakland_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip"
    )
    dup_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"
    manual_gate_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip"

    cvr_csv = (
        "Cast Vote Record,Precinct,Ballot Style,US President\n1,P1,BS1,Alice\n2,P1,BS1,Bob\n"
    ).encode("utf-8")
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("cvr.csv", cvr_csv)
    zip_payload = zip_buf.getvalue()

    sauk_rows, sauk_blobs = _split_into_part_records(
        sauk_key,
        zip_payload,
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    oak_rows, oak_blobs = _split_into_part_records(
        oakland_key,
        zip_payload,
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    dup_rows, dup_blobs = _split_into_part_records(dup_key, gzip.compress(cvr_csv), n_parts=2)
    gate_rows, gate_blobs = _split_into_part_records(manual_gate_key, zip_payload, n_parts=2)

    all_rows = sauk_rows + oak_rows + dup_rows + gate_rows
    all_blobs = {**sauk_blobs, **oak_blobs, **dup_blobs, **gate_blobs}

    admitted, excluded = group_and_filter_chunked_archives(all_rows, categories=["cvr"])
    assert {a.base_key for a in admitted} == {sauk_key, oakland_key}
    excl_keys = {e["base_key"] for e in excluded}
    assert dup_key in excl_keys
    assert manual_gate_key in excl_keys

    stage = tmp_path / "stage_remap"
    catalog = run_chunked_normalization(
        all_rows,
        client=_FakeR2Client(all_blobs),  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert catalog["summary"]["processed_archives"] == 2
    assert catalog["summary"]["failed_archives"] == 0

    pqs = sorted((stage / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(pqs) == 2
    for pq_path in pqs:
        rec = verify_parquet_receipt(pq_path)
        assert rec["source_urls"]
        assert rec["raw_sha256"]
        assert rec["adapter_id"] == "cvr_canonical"
        assert rec["parser_version"]
        assert rec["extra_meta"]["remapped_from_r2_key"]
        assert rec["extra_meta"]["remap_reason"]

    audit = audit_silver_directory(
        stage / "silver" / "v1",
        visibility="public",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0, audit["p0_failures"]
    assert audit["verdict"] == "PASS"


def _make_nc_provisional_tsv_text(n_rows: int = 40) -> str:
    cols = [
        "county_desc",
        "election_lbl",
        "election_desc",
        "voter_reg_num",
        "ncid",
        "full_name",
        "res_addr_street",
        "res_city",
        "res_state",
        "res_zip",
        "phone_num",
        "birth_year",
        "party_cd",
        "race_code",
        "ethnic_code",
        "gender_code",
        "precinct_desc",
        "vtd_desc",
        "voted_method",
        "reason_desc",
        "status_desc",
        "not_counted_reason",
        "ballot_style",
    ]
    assert len(cols) == 23
    lines = ["\t".join(cols)]
    for i in range(n_rows):
        # Embed SQL Server isolated \x00 NULLs between tabs (\t\x00\t) on EVERY row (>2% NULs!)
        row = [
            "WAKE",
            "11/05/2024",
            "2024 GENERAL",
            f"000{10000 + i}",
            f"NC{900000 + i}",
            f"JANE DOE {i}",
            f"{100 + i} MAIN ST",
            "RALEIGH",
            "NC",
            "27601",
            "\x00",  # SQL Server NULL phone_num
            "1985",
            "DEM",
            "\x00",  # SQL Server NULL race_code
            "\x00",  # SQL Server NULL ethnic_code
            "F",
            "PCT 01-01",
            "\x00",  # SQL Server NULL vtd_desc
            "PROVISIONAL",
            "NO RECORD OF REGISTRATION",
            "COUNTED",
            "\x00",  # SQL Server NULL not_counted_reason
            "G001",
        ]
        lines.append("\t".join(row))
    return "\r\n".join(lines) + "\r\n"


def test_nc_provisional_utf16_sqlserver_nulls_into_ring_p_enclave(tmp_path: Path) -> None:
    """NC provisional UTF-16LE BOM & BOM-less .txt(.gz) with \\t\\x00\\t load cleanly to Ring-P."""
    tsv_text = _make_nc_provisional_tsv_text(n_rows=40)
    # File 1: UTF-16LE WITH BOM (.txt)
    utf16_bom_bytes = tsv_text.encode("utf-16")
    # File 2: BOM-less UTF-16LE (.txt.gz)
    utf16_bomless_gz = gzip.compress(tsv_text.encode("utf-16-le"))

    rk_txt = "raw/fetched-tier-bc/tier1_nc/nc_provisional/provisional_20241105.txt"
    rk_gz = "raw/fetched-tier-bc/tier1_nc/nc_provisional/provisional_20201103.txt.gz"
    records = [
        {
            "r2_key": rk_txt,
            "sha256": hashlib.sha256(utf16_bom_bytes).hexdigest(),
            "stored_bytes": len(utf16_bom_bytes),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc_provisional",
            "source_trust": "official_or_primary",
            "vendor_hint": "",
            "columns_json": json.dumps(
                ["voter_reg_num", "full_name", "res_addr_street", "phone_num"]
            ),
            "pii_columns_json": json.dumps(
                ["voter_reg_num", "full_name", "res_addr_street", "phone_num"]
            ),
        },
        {
            "r2_key": rk_gz,
            "sha256": hashlib.sha256(utf16_bomless_gz).hexdigest(),
            "stored_bytes": len(utf16_bomless_gz),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc_provisional",
            "source_trust": "official_or_primary",
            "vendor_hint": "",
            "columns_json": "[]",
            "pii_columns_json": "[]",
        },
    ]
    blobs = {rk_txt: utf16_bom_bytes, rk_gz: utf16_bomless_gz}

    # Verify BOTH small-file pandas path (high threshold) and large-file DuckDB path (low).
    for label, threshold in (("small", 15 * 1024 * 1024), ("duckdb", 64)):
        stage = tmp_path / f"stage_nc_prov_{label}"
        catalog = run_private_enclave_normalization(
            records,
            client=_FakeR2Client(blobs),  # type: ignore[arg-type]
            stage_dir=stage,
            bucket="dad-spicygov-raw",
            min_free_gib=0.1,
            workers=1,
            duckdb_csv_threshold_bytes=threshold,
            enforce_license_gate=False,
        )
        assert catalog["summary"]["processed_single_files"] == 2
        assert catalog["summary"]["failed_single_files"] == 0
        # NEVER leaks into public Ring-0 silver/v1/!
        assert not (stage / "silver" / "v1").exists()

        pqs = sorted((stage / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
        assert len(pqs) == 2
        for pq_path in pqs:
            df = pd.read_parquet(pq_path)
            assert len(df) == 40
            for expected_col in ("voter_reg_num", "full_name", "res_addr_street", "phone_num"):
                assert expected_col in df.columns
            # Zero NUL characters survived into cell values
            for col in ("full_name", "phone_num", "res_addr_street"):
                assert not df[col].astype(str).str.contains("\x00", regex=False).any()

            rec = verify_parquet_receipt(pq_path)
            assert rec["receipt_version"] == "silver_receipt.v2"
            assert rec["visibility"] == "private"
            assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
            assert rec["silver_r2_key"].startswith(f"{PRIVATE_SILVER_PREFIX}/tabular/")
            assert rec["source_urls"]
            assert rec["raw_sha256"]
            assert rec["adapter_id"]
            assert rec["parser_version"]
            assert rec["conservation"]["bad_rows"] == 0

        audit = audit_silver_directory(
            stage / "silver_private" / "v1",
            visibility="private",
            require_receipts=True,
            require_documented_provenance=True,
        )
        assert audit["p0_failure_count"] == 0


def _build_nc_absentee_deep_cp1252_zip(*, utf8_prefix_rows: int) -> tuple[bytes, int]:
    """Build a 42-col NC absentee ZIP with a clean UTF-8 prefix and deep cp1252 voter rows."""
    cols = [
        "county_desc",
        "voter_reg_num",
        "ncid",
        "voter_last_name",
        "voter_first_name",
        "voter_middle_name",
        "race",
        "ethnicity",
        "gender",
        "age",
        "voter_street_address",
        "voter_city",
        "voter_state",
        "voter_zip",
        "ballot_mail_street_address",
        "ballot_mail_city",
        "ballot_mail_state",
        "ballot_mail_zip",
        "other_city_state_zip",
        "relative_request_name",
        "relative_request_address",
        "relative_request_city",
        "relative_request_state",
        "relative_request_zip",
        "election_dt",
        "voter_party_code",
        "precinct_desc",
        "cong_dist_desc",
        "nc_house_desc",
        "nc_senate_desc",
        "ballot_req_delivery_type",
        "ballot_req_type",
        "ballot_request_party",
        "ballot_req_dt",
        "ballot_send_dt",
        "ballot_rtn_dt",
        "ballot_rtn_status",
        "site_name",
        "sdr",
        "mail_veri_status",
        "ballot_style",
        "ballot_rtn_method",
    ]
    assert len(cols) == 42
    lines: list[bytes] = [(",".join(cols) + "\n").encode("utf-8")]
    # Row 0: valid UTF-8 multibyte name that MUST NOT suffer cp1252 mojibake!
    utf8_row = ["WAKE", "0000001", "NC000001", "García", "José", "M"] + ["VAL"] * 36
    lines.append((",".join(utf8_row) + "\n").encode("utf-8"))
    # Pad with clean UTF-8 rows to push cp1252 bytes deep past 256 KiB / 2 MiB probe windows!
    pad_tail = ",".join(["PADDING_VALUE_LONG_ADDR"] * 36)
    for i in range(utf8_prefix_rows):
        lines.append(f"WAKE,000{i + 2},NC{i + 2},SMITH,JANE,A,{pad_tail}\n".encode("utf-8"))
    # Deep cp1252 row with smart apostrophe (0x92), accented é (0xe9), and ñ (0xf1)
    # — these bytes in 0x80..0x9F trip DuckDB's 'File is not latin-1 encoded' AND UTF-8 rejects!
    cp1252_prefix = b"WAKE,9990001,NC999001,O\x92Brien,Pe\xf1a,Jos\xe9,"
    lines.append(cp1252_prefix + (",".join(["DEEP_CP1252"] * 36) + "\n").encode("ascii"))
    # Deep undefined-cp1252 byte (0x81) to verify utf-8(errors="replace") final fallback!
    undef_prefix = b"WAKE,9990002,NC999002,Ctrl\x81Name,Alex,B,"
    lines.append(undef_prefix + (",".join(["DEEP_REPLACE"] * 36) + "\n").encode("ascii"))

    csv_bytes = b"".join(lines)
    total_data_rows = len(lines) - 1
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("absentee_20241105.csv", csv_bytes)
    return buf.getvalue(), total_data_rows


def test_nc_absentee_zip_deep_cp1252_streaming_past_256k_and_2m(tmp_path: Path) -> None:
    """NC absentee ZIPs with deep cp1252 (past 256 KiB and past 2 MiB) load with bad_rows=0."""
    # Case 1 (~300 KiB uncompressed, cp1252 inside 2 MiB probe window -> immediate mixed transcode)
    zip_2024, rows_2024 = _build_nc_absentee_deep_cp1252_zip(utf8_prefix_rows=400)
    # Case 2 (>2.2 MiB uncompressed, cp1252 PAST 2 MiB probe window -> catches DuckDB deep failure!)
    zip_2026, rows_2026 = _build_nc_absentee_deep_cp1252_zip(utf8_prefix_rows=2600)

    rk_2024 = "raw/fetched-tier-bc/tier1_nc/nc_absentee/absentee_20241105.zip"
    rk_2026 = "raw/fetched-tier-bc/tier1_nc/nc_absentee/absentee_20261103.zip"
    records = [
        {
            "r2_key": rk_2024,
            "sha256": hashlib.sha256(zip_2024).hexdigest(),
            "stored_bytes": len(zip_2024),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc_absentee",
            "source_trust": "official_or_primary",
            "vendor_hint": "",
            "columns_json": json.dumps(
                ["voter_reg_num", "voter_last_name", "voter_street_address"]
            ),
            "pii_columns_json": json.dumps(
                ["voter_reg_num", "voter_last_name", "voter_street_address"]
            ),
        },
        {
            "r2_key": rk_2026,
            "sha256": hashlib.sha256(zip_2026).hexdigest(),
            "stored_bytes": len(zip_2026),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc_absentee",
            "source_trust": "official_or_primary",
            "vendor_hint": "",
            "columns_json": json.dumps(
                ["voter_reg_num", "voter_last_name", "voter_street_address"]
            ),
            "pii_columns_json": json.dumps(
                ["voter_reg_num", "voter_last_name", "voter_street_address"]
            ),
        },
    ]
    blobs = {rk_2024: zip_2024, rk_2026: zip_2026}

    stage = tmp_path / "stage_nc_abs"
    catalog = run_private_enclave_normalization(
        records,
        client=_FakeR2Client(blobs),  # type: ignore[arg-type]
        stage_dir=stage,
        bucket="dad-spicygov-raw",
        min_free_gib=0.1,
        workers=1,
        duckdb_csv_threshold_bytes=1024,  # Force DuckDB streaming path for both ZIPs!
        enforce_license_gate=False,
    )
    assert catalog["summary"]["processed_single_files"] == 2
    assert catalog["summary"]["failed_single_files"] == 0
    assert not (stage / "silver" / "v1").exists()

    pqs = sorted((stage / "silver_private" / "v1" / "tabular").glob("priv_tab_*.parquet"))
    assert len(pqs) == 2

    expected_counts = {rk_2024: rows_2024, rk_2026: rows_2026}
    seen_rks: set[str] = set()
    for pq_path in pqs:
        df = pd.read_parquet(pq_path)
        rk = str(df["_source_r2_key"].iloc[0])
        seen_rks.add(rk)
        assert len(df) == expected_counts[rk]
        # Verify valid UTF-8 row preserved without mojibake AND cp1252 row decoded cleanly!
        last_names = set(df["voter_last_name"].astype(str))
        assert "García" in last_names
        assert "O\u2019Brien" in last_names
        assert "Peña" in set(df["voter_first_name"].astype(str))
        assert "José" in set(df["voter_first_name"].astype(str))
        # Undefined-cp1252 0x81 now decodes cleanly via targeted CP850 handler ('CtrlüName')
        assert "CtrlüName" in last_names

        rec = verify_parquet_receipt(pq_path)
        assert rec["receipt_version"] == "silver_receipt.v2"
        assert rec["visibility"] == "private"
        assert rec["enclave_classification"] == ENCLAVE_CLASSIFICATION
        assert rec["silver_r2_key"].startswith(f"{PRIVATE_SILVER_PREFIX}/tabular/")
        assert rec["source_urls"] == [f"r2://dad-spicygov-raw/{rk}"]
        assert rec["raw_sha256"][rk]
        assert rec["adapter_id"]
        assert rec["parser_version"]
        assert rec["conservation"]["bad_rows"] == 0
        assert rec["conservation"]["silver_rows"] == expected_counts[rk]
    assert seen_rks == {rk_2024, rk_2026}

    audit = audit_silver_directory(
        stage / "silver_private" / "v1",
        visibility="private",
        require_receipts=True,
        require_documented_provenance=True,
    )
    assert audit["p0_failure_count"] == 0

    # Negative control: genuinely ragged CSV row inside private enclave MUST fail closed
    # (never silently drop rows via ignore_errors=true)!
    ragged_csv = (
        b"voter_reg_num,full_name,res_addr_street\n1,Alice,123 Main\n2,Broken,Only,Too,Many,Cols\n"
    )
    rk_ragged = "raw/fetched-tier-bc/tier1_nc/nc_absentee/absentee_ragged.csv"
    ragged_rec = [
        {
            "r2_key": rk_ragged,
            "sha256": hashlib.sha256(ragged_csv).hexdigest(),
            "stored_bytes": len(ragged_csv),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tier1_nc_absentee",
            "source_trust": "official_or_primary",
            "vendor_hint": "",
            "columns_json": json.dumps(["voter_reg_num", "full_name", "res_addr_street"]),
            "pii_columns_json": json.dumps(["voter_reg_num", "full_name", "res_addr_street"]),
        }
    ]
    cat_rag = run_private_enclave_normalization(
        ragged_rec,
        client=_FakeR2Client({rk_ragged: ragged_csv}),  # type: ignore[arg-type]
        stage_dir=tmp_path / "stage_ragged",
        min_free_gib=0.1,
        workers=1,
        duckdb_csv_threshold_bytes=16,
        enforce_license_gate=False,
    )
    assert cat_rag["summary"]["processed_single_files"] == 0
    assert cat_rag["summary"]["failed_single_files"] == 1


def test_dominion_zeroed_prefix_manifest_skipped_without_crashing(tmp_path: Path) -> None:
    """Zeroed-prefix ContestManifest.json skips cleanly while CandidateManifest + CVR survive."""
    from r2_silver_intake.intake.adapters.cvr_canonical import (
        load_dominion_manifest_bundle_from_zip,
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 10, "Description": "US President"}]}),
        )
        zf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 101, "Description": "Alice Candidate"}]}),
        )
        zf.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "CountingGroupId": "Mail",
                            "Original": {
                                "PrecinctPortionId": "P1",
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 10,
                                                "Undervotes": 0,
                                                "Overvotes": 0,
                                                "Marks": [{"CandidateId": 101, "IsVote": True}],
                                            }
                                        ]
                                    }
                                ],
                            },
                        }
                    ]
                }
            ),
        )
        cand_offset = zf.getinfo("CandidateManifest.json").header_offset

    raw = bytearray(buf.getvalue())
    raw[:cand_offset] = b"\x00" * cand_offset
    zip_bytes = bytes(raw)

    # Direct unit test on load_dominion_manifest_bundle_from_zip(skipped_members=...)
    direct_skips: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        (contests, candidates, _, _), _ = load_dominion_manifest_bundle_from_zip(
            zf, skipped_members=direct_skips
        )
    assert contests == {}
    assert candidates == {"101": "Alice Candidate"}
    assert len(direct_skips) == 1
    assert direct_skips[0]["member"] == "ContestManifest.json"
    assert direct_skips[0]["error"]

    base_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/zeroed_manifest_dom.zip"
    rows, blobs = _split_into_part_records(base_key, zip_bytes, n_parts=2)
    stage = tmp_path / "stage_dom_zeroed"
    catalog = run_chunked_normalization(
        rows,
        client=_FakeR2Client(blobs),  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert catalog["summary"]["processed_archives"] == 1
    assert catalog["summary"]["failed_archives"] == 0
    rep = catalog["archives"][0]
    assert rep["skipped_members_by_reason"] == {"corrupt_zip_member": 1}
    assert rep["source_gaps"][0]["gap_reason"] == "corrupt_member_skipped"
    assert rep["source_gaps"][0]["member"] == "ContestManifest.json"

    pqs = list((stage / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(pqs) == 1
    df = pd.read_parquet(pqs[0])
    assert int(df["votes"].sum()) == 1
    assert set(df["selection_name"]) == {"Alice Candidate"}


def test_nested_zip_counts_only_leaf_members_2_of_2(tmp_path: Path) -> None:
    """Nested ZIP inside chunked ZIP reports total_members=2, processed_members=2 (not 3/3)."""
    from r2_silver_intake.cli.normalize_r2_chunked import _stream_cvr_zip_path

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as izf:
        izf.writestr("a.csv", "Cast Vote Record,Precinct,President\n1,P1,Alice\n")
        izf.writestr("b.csv", "Cast Vote Record,Precinct,President\n2,P2,Bob\n")

    outer_path = tmp_path / "outer.zip"
    with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as ozf:
        ozf.writestr("inner.zip", inner_buf.getvalue())

    member_stats: dict[str, int] = {}
    skipped_members: list[dict[str, Any]] = []
    df = _stream_cvr_zip_path(
        outer_path,
        source_r2_key="raw/test/outer.zip",
        source_sha256="a" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_path,
        skipped_members=skipped_members,
        member_stats=member_stats,
    )
    assert int(df["votes"].sum()) == 2
    assert member_stats["total_members"] == 2
    assert member_stats["processed_members"] == 2
    assert skipped_members == []


def test_corrupt_gz_and_empty_readme_cannot_mask_all_corrupt(tmp_path: Path) -> None:
    """Corrupt .gz records corrupt_zip_member; empty README.txt cannot mask all_corrupt."""
    import pytest

    from r2_silver_intake.cli.normalize_r2_chunked import _stream_cvr_zip_path

    # Case 1: Corrupt .gz + intact sibling CSV -> corrupt_zip_member recorded, intact row kept.
    mixed_path = tmp_path / "corrupt_gz_with_good.zip"
    with zipfile.ZipFile(mixed_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("broken.csv.gz", b"\x1f\x8b\x08\x00not-valid-gzip-stream")
        zf.writestr("good.csv", "Cast Vote Record,Precinct,President\n1,P1,Alice\n")

    skipped_mixed: list[dict[str, Any]] = []
    stats_mixed: dict[str, int] = {}
    df_mixed = _stream_cvr_zip_path(
        mixed_path,
        source_r2_key="raw/test/corrupt_gz_with_good.zip",
        source_sha256="b" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_path,
        skipped_members=skipped_mixed,
        member_stats=stats_mixed,
    )
    assert int(df_mixed["votes"].sum()) == 1
    assert len(skipped_mixed) == 1
    assert skipped_mixed[0]["member"] == "broken.csv.gz"
    assert str(skipped_mixed[0]["reason"]).startswith("corrupt_zip_member:")

    # Case 2: Empty README.txt + corrupt .csv.gz -> MUST fail closed with all_zip_members_corrupt.
    masked_path = tmp_path / "empty_readme_and_corrupt_gz.zip"
    with zipfile.ZipFile(masked_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", "")
        zf.writestr("broken.csv.gz", b"\x1f\x8b\x08\x00not-valid-gzip-stream")

    with pytest.raises(zipfile.BadZipFile, match="all_zip_members_corrupt"):
        _stream_cvr_zip_path(
            masked_path,
            source_r2_key="raw/test/empty_readme_and_corrupt_gz.zip",
            source_sha256="c" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path,
            skipped_members=[],
            member_stats={},
        )


def test_extra_quarantine_hard_blocks_still_rejected_on_remap_and_la_vsap(tmp_path: Path) -> None:
    """Hard-block extra_quarantine tokens fail closed even for S1-remapped and LA VSAP keys."""
    import pytest

    from r2_silver_intake.cli.normalize_r2_chunked import (
        ChunkedArchive,
        ChunkPart,
        extract_cvr_archive,
    )

    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    la_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz"
    payload = b"dummy"
    sauk_rows, _ = _split_into_part_records(
        sauk_key,
        payload,
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    la_rows, _ = _split_into_part_records(
        la_key,
        payload,
        n_parts=2,
        quarantine_reason="UNMAPPED_VSAP_CODEBOOK",
        route="quarantine_defer_vsap_parser",
    )

    for hard_reason in ("pii_manual_hold", "ocr_required", "EMPTY_OR_CORRUPT", "probe_error:boom"):
        admitted, excluded = group_and_filter_chunked_archives(
            sauk_rows + la_rows,
            extra_quarantine={sauk_key: hard_reason, la_key: hard_reason},
            categories=["cvr"],
        )
        assert admitted == []
        assert {e["base_key"] for e in excluded} == {sauk_key, la_key}
        assert all(e["reason"] == hard_reason for e in excluded)

    raw_dummy = tmp_path / "dummy.zip"
    raw_dummy.write_bytes(payload)
    for key, hard_reason in ((sauk_key, "pii_manual_hold"), (la_key, "ocr_required")):
        arch = ChunkedArchive(
            base_key=key,
            slug=archive_slug(key),
            category="cvr",
            source_group="votedatabase_cvr_mirror",
            source_trust="unverified_third_party_mirror",
            parts=(
                ChunkPart(
                    r2_key=f"{key}.part000",
                    part_index=0,
                    sha256="0" * 64,
                    stored_bytes=len(payload),
                    license_class="open_academic_civic",
                    quarantine_reason="",
                    route="",
                    source_group="votedatabase_cvr_mirror",
                    source_trust="unverified_third_party_mirror",
                    vendor_hint="",
                ),
            ),
            total_bytes=len(payload),
        )
        with pytest.raises(ValueError, match="hard-blocked"):
            extract_cvr_archive(
                arch,
                raw_dummy,
                "0" * 64,
                tmp_root=tmp_path,
                stage_dir=tmp_path / "stage",
                client=None,
                bucket="dad-spicygov-raw",
                upload=False,
                keep_local=True,
                extra_quarantine={key: hard_reason},
            )


def test_s1_chunked_remap_unconditionally_overwrites_cycle_and_formats_county(
    tmp_path: Path,
) -> None:
    """S1 remap overwrites wrong non-empty election_label and uses 'County, ST' formatting."""
    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ElectionEventManifest.json",
            json.dumps(
                {
                    "List": [
                        {
                            "Description": "Wrong Label 2024",
                            "Jurisdiction": "Wrong County, WI",
                            "ElectionDate": "20241105",
                        }
                    ]
                }
            ),
        )
        zf.writestr(
            "ContestManifest.json",
            json.dumps({"List": [{"Id": 1, "Description": "President"}]}),
        )
        zf.writestr(
            "CandidateManifest.json",
            json.dumps({"List": [{"Id": 2, "Description": "Alice"}]}),
        )
        zf.writestr(
            "CvrExport_0.json",
            json.dumps(
                {
                    "Sessions": [
                        {
                            "CountingGroupId": "Mail",
                            "Original": {
                                "PrecinctPortionId": "P1",
                                "Cards": [
                                    {
                                        "Contests": [
                                            {
                                                "Id": 1,
                                                "Marks": [{"CandidateId": 2, "IsVote": True}],
                                            }
                                        ]
                                    }
                                ],
                            },
                        }
                    ]
                }
            ),
        )
    sauk_rows, sauk_blobs = _split_into_part_records(
        sauk_key,
        buf.getvalue(),
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    stage = tmp_path / "stage_sauk_overwrite"
    catalog = run_chunked_normalization(
        sauk_rows,
        client=_FakeR2Client(sauk_blobs),  # type: ignore[arg-type]
        stage_dir=stage,
        categories=["cvr"],
        min_free_gib=0.1,
    )
    assert catalog["summary"]["processed_archives"] == 1
    pqs = list((stage / "silver" / "v1" / "cvr_canonical").glob("chunk_cvr_*.parquet"))
    assert len(pqs) == 1
    df = pd.read_parquet(pqs[0])
    assert set(df["election_label"]) == {"2020G"}
    assert set(df["jurisdiction_name"]) == {"Taylor, TX"}


def test_clearballot_double_underscore_sidecar_and_wy_dem_ballots_hardening() -> None:
    """ClearBallot __precincts sidecar matches and WY Dem RCV fails closed / conserves empty."""
    import pytest

    from r2_silver_intake.intake.adapters.cvr_canonical import (
        is_clearballot_sidecar_member,
        parse_wy_dem_ballots_json,
    )

    assert is_clearballot_sidecar_member("or/pre2024__wasco__precincts.csv.gz") is True
    assert is_clearballot_sidecar_member("or/pre2024__wasco__parties.csv.gz") is True
    assert is_clearballot_sidecar_member("or/pre2024__wasco__choices.csv.gz") is True
    assert is_clearballot_sidecar_member("or/pre2024__wasco__contests.csv.gz") is True
    assert is_clearballot_sidecar_member("or/pre2024__wasco__cvr.csv.gz") is False

    # Valid empty votes: [] emits explicit rank_1 UNDERVOTE so ballot count is conserved.
    payload = json.dumps(
        {
            "ballots": [
                {"id": "b1", "votes": ["Joe Biden"]},
                {"id": "b2", "votes": []},
            ]
        }
    ).encode("utf-8")
    df = parse_wy_dem_ballots_json(payload, source_r2_key="raw/test/wy.json")
    assert int(df["votes"].sum()) == 2
    uv = df.loc[df["is_undervote"]]
    assert len(uv) == 1
    assert int(uv.iloc[0]["votes"]) == 1
    assert uv.iloc[0]["selection_name"] == "UNDERVOTE"
    assert uv.iloc[0]["contest_name"] == "2020 Wyoming Democratic Caucus | rcv_rank_1"

    # Malformed non-mapping ballot entry and non-list votes must fail closed.
    with pytest.raises(ValueError, match="wy_dem_ballots_json_malformed_ballot"):
        parse_wy_dem_ballots_json(
            json.dumps({"ballots": ["not-an-object"]}).encode("utf-8"),
            source_r2_key="raw/test/wy_bad1.json",
        )
    with pytest.raises(ValueError, match="wy_dem_ballots_json_malformed_votes"):
        parse_wy_dem_ballots_json(
            json.dumps({"ballots": [{"votes": "Joe Biden"}]}).encode("utf-8"),
            source_r2_key="raw/test/wy_bad2.json",
        )


def test_healthy_nested_zip_with_corrupt_outer_manifest_and_sibling_succeeds(
    tmp_path: Path,
) -> None:
    """Healthy nested CVR .zip + corrupt outer manifest/sibling CSV succeeds (no false raise)."""
    import pytest

    from r2_silver_intake.cli.normalize_r2_chunked import _stream_cvr_zip_path

    # Build a valid inner CVR zip with 2 leaf CSVs.
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as izf:
        izf.writestr("a.csv", "Cast Vote Record,Precinct,President\n1,P1,Alice\n")
        izf.writestr("b.csv", "Cast Vote Record,Precinct,President\n2,P2,Bob\n")

    # Outer zip: corrupt ContestManifest.json, corrupt sibling .csv.gz, healthy inner.zip.
    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w", compression=zipfile.ZIP_DEFLATED) as ozf:
        ozf.writestr("ContestManifest.json", b'{"List": [{"Id": 10}]}')
        ozf.writestr("broken.csv.gz", b"\x1f\x8b\x08\x00not-valid-gzip")
        ozf.writestr("inner.zip", inner_buf.getvalue())
        broken_offset = ozf.getinfo("broken.csv.gz").header_offset

    # Zero out ContestManifest.json entry payload/header bytes so reading it fails.
    raw = bytearray(outer_buf.getvalue())
    raw[:broken_offset] = b"\x00" * broken_offset
    outer_path = tmp_path / "nested_healthy_with_corrupt_outer.zip"
    outer_path.write_bytes(bytes(raw))

    skipped_members: list[dict[str, Any]] = []
    member_stats: dict[str, int] = {}
    df = _stream_cvr_zip_path(
        outer_path,
        source_r2_key="raw/test/nested_healthy_with_corrupt_outer.zip",
        source_sha256="d" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_path,
        skipped_members=skipped_members,
        member_stats=member_stats,
    )
    assert int(df["votes"].sum()) == 2
    assert set(df["selection_name"]) == {"Alice", "Bob"}
    # No double counting: 2 leaf CSVs + 2 corrupt outer members (manifest + broken.csv.gz).
    assert member_stats["processed_members"] == 2
    assert member_stats["total_members"] == 4
    assert member_stats["corrupt_members_count"] == 2
    assert len(skipped_members) == 2

    # Sanity check: corrupt-only nested zip still fails closed with all_zip_members_corrupt.
    bad_outer = tmp_path / "nested_corrupt_only.zip"
    with zipfile.ZipFile(bad_outer, "w", compression=zipfile.ZIP_DEFLATED) as ozf:
        ozf.writestr("inner_bad.zip", b"PK\x03\x04not-a-valid-zip-at-all")
    with pytest.raises(zipfile.BadZipFile, match="all_zip_members_corrupt"):
        _stream_cvr_zip_path(
            bad_outer,
            source_r2_key="raw/test/nested_corrupt_only.zip",
            source_sha256="e" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path,
            skipped_members=[],
            member_stats={},
        )


def test_extract_cvr_archive_direct_call_gates(tmp_path: Path) -> None:
    """Direct extract_cvr_archive rejects duplicates, encrypted, non-CVR remap, manual & VSAP."""
    import pytest

    from r2_silver_intake.cli.normalize_r2_chunked import (
        ChunkedArchive,
        ChunkPart,
        extract_cvr_archive,
    )
    from r2_silver_intake.intake.adapters.cvr_canonical import assert_cvr_source_allowed
    from r2_silver_intake.intake.oracle import (
        KNOWN_DUPLICATE_MIRROR_KEYS,
        KNOWN_ENCRYPTED_ARCHIVE_KEYS,
        KNOWN_MANUAL_REVIEW_GATES,
        RemapDirective,
    )

    payload = b"dummy"
    raw_dummy = tmp_path / "dummy.zip"
    raw_dummy.write_bytes(payload)

    def _make_arch(
        key: str,
        *,
        remap_directive: RemapDirective | None = None,
    ) -> ChunkedArchive:
        return ChunkedArchive(
            base_key=key,
            slug=archive_slug(key),
            category="cvr",
            source_group="votedatabase_cvr_mirror",
            source_trust="unverified_third_party_mirror",
            parts=(
                ChunkPart(
                    r2_key=f"{key}.part000",
                    part_index=0,
                    sha256="0" * 64,
                    stored_bytes=len(payload),
                    license_class="open_academic_civic",
                    quarantine_reason="",
                    route="",
                    source_group="votedatabase_cvr_mirror",
                    source_trust="unverified_third_party_mirror",
                    vendor_hint="",
                ),
            ),
            total_bytes=len(payload),
            remap_directive=remap_directive,
        )

    def _call(arch: ChunkedArchive, extra_q: dict[str, str] | None = None) -> None:
        extract_cvr_archive(
            arch,
            raw_dummy,
            "0" * 64,
            tmp_root=tmp_path,
            stage_dir=tmp_path / "stage",
            client=None,
            bucket="dad-spicygov-raw",
            upload=False,
            keep_local=True,
            extra_quarantine=extra_q or {},
        )

    # 1. KNOWN_DUPLICATE_MIRROR_KEYS rejected (even with a synthetic remap_directive).
    dup_key = next(iter(KNOWN_DUPLICATE_MIRROR_KEYS))
    with pytest.raises(ValueError, match="quarantined mirror key"):
        _call(
            _make_arch(
                dup_key, remap_directive=RemapDirective(r2_key=dup_key, remap_route="cvr_canonical")
            )
        )

    # 2. KNOWN_ENCRYPTED_ARCHIVE_KEYS rejected (even with a synthetic remap_directive).
    enc_key = next(iter(KNOWN_ENCRYPTED_ARCHIVE_KEYS))
    with pytest.raises(ValueError, match="quarantined mirror key"):
        _call(
            _make_arch(
                enc_key, remap_directive=RemapDirective(r2_key=enc_key, remap_route="cvr_canonical")
            )
        )

    # 3. Non-CVR remap_route rejected on both extract_cvr_archive and group_and_filter.
    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    non_cvr_dir = RemapDirective(r2_key=sauk_key, remap_route="tabular")
    with pytest.raises(ValueError, match="non-CVR remapped"):
        _call(_make_arch(sauk_key, remap_directive=non_cvr_dir))

    faulkner_key = "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv"
    faulkner_rows, _ = _split_into_part_records(
        faulkner_key,
        payload,
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    admitted_f, excluded_f = group_and_filter_chunked_archives(
        faulkner_rows,
        categories=["cvr"],
    )
    assert admitted_f == []
    assert any(
        e["base_key"] == faulkner_key and e["reason"] == "remapped_non_cvr_route:tabular"
        for e in excluded_f
    )

    # 4. Manual review gates rejected with case and .partNNN variations.
    manual_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))
    for variant in (manual_key.lower(), f"{manual_key}.part000", f"{manual_key.upper()}.part001"):
        with pytest.raises(ValueError, match="manual-review gated"):
            _call(_make_arch(variant))

    # 5. Unremapped MISLABELED_STATE on extra_quarantine still rejected even when LA VSAP matches.
    la_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz"
    with pytest.raises(ValueError, match="audit-quarantined key"):
        _call(_make_arch(la_key), extra_q={la_key: "MISLABELED_STATE"})

    # 6. cvr_canonical.assert_cvr_source_allowed allows only remappable mislabels on S1 CVR remaps.
    assert_cvr_source_allowed(
        sauk_key,
        quarantine_reason="MISLABELED_STATE",
        extra_quarantine_keys={sauk_key: "MISLABELED_STATE"},
    )
    assert_cvr_source_allowed(
        sauk_key,
        quarantine_reason="MISLABELED_CYCLE",
        extra_quarantine_keys={sauk_key: "MISLABELED_CYCLE"},
    )
    for blocked_reason in (
        "EMPTY_OR_CORRUPT",
        "ENCRYPTED_ARCHIVE",
        "MISLABELED_STATE;ENCRYPTED_ARCHIVE",
        "DUPLICATE_MIRROR_CVR",
        "pii_manual_hold",
        "ocr_required",
        "probe_error:boom",
        "manual",
        "DUPLICATE_MIRROR",
    ):
        with pytest.raises(ValueError):
            assert_cvr_source_allowed(sauk_key, extra_quarantine_keys={sauk_key: blocked_reason})
    for blocked_q in (
        "EMPTY_OR_CORRUPT",
        "ENCRYPTED_ARCHIVE",
        "DUPLICATE_MIRROR_CVR",
        "pii_found",
        "ocr_required",
        "probe_error:x",
        "manual",
    ):
        with pytest.raises(ValueError):
            assert_cvr_source_allowed(sauk_key, quarantine_reason=blocked_q)

    # 7. FF-FinalD: group_and_filter scopes LA VSAP extra_quarantine to UNMAPPED_VSAP_CODEBOOK
    # and blocks S1-remapped ENCRYPTED_ARCHIVE.
    la_rows_ok, _ = _split_into_part_records(
        la_key,
        payload,
        n_parts=2,
        quarantine_reason="UNMAPPED_VSAP_CODEBOOK",
        route="quarantine_mislabel",
    )
    la_admitted, la_excluded = group_and_filter_chunked_archives(
        la_rows_ok,
        categories=["cvr"],
        extra_quarantine={la_key: "UNMAPPED_VSAP_CODEBOOK"},
    )
    assert len(la_admitted) == 1 and la_excluded == []

    for bad_la_reason in ("MISLABELED_STATE", "DUPLICATE_MIRROR_CVR", "ENCRYPTED_ARCHIVE"):
        la_bad_adm, la_bad_excl = group_and_filter_chunked_archives(
            la_rows_ok,
            categories=["cvr"],
            extra_quarantine={la_key: bad_la_reason},
        )
        assert la_bad_adm == [] and len(la_bad_excl) == 1

    sauk_rows, _ = _split_into_part_records(
        sauk_key,
        payload,
        n_parts=2,
        quarantine_reason="MISLABELED_STATE",
        route="quarantine_mislabel",
    )
    sauk_adm, sauk_excl = group_and_filter_chunked_archives(
        sauk_rows,
        categories=["cvr"],
        extra_quarantine={sauk_key: "ENCRYPTED_ARCHIVE"},
    )
    assert sauk_adm == [] and len(sauk_excl) == 1

    # 8. FF-FinalD: direct-call extract_cvr_archive ignores synthetic remap_directive when checking
    # extra_quarantine, and validates each part key / part.quarantine_reason.
    unremapped_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__adams__cvr.zip"
    synthetic_dir = RemapDirective(r2_key=unremapped_key, remap_route="cvr_canonical")
    with pytest.raises(ValueError, match="audit-quarantined key"):
        _call(
            _make_arch(unremapped_key, remap_directive=synthetic_dir),
            extra_q={unremapped_key: "MISLABELED_STATE"},
        )

    la_part_arch = _make_arch(la_key)
    with pytest.raises(ValueError, match="audit-quarantined key"):
        _call(la_part_arch, extra_q={f"{la_key}.part000": "MISLABELED_STATE"})

    bad_part_q = ChunkedArchive(
        base_key=unremapped_key,
        slug=archive_slug(unremapped_key),
        category="cvr",
        source_group="votedatabase_cvr_mirror",
        source_trust="unverified_third_party_mirror",
        parts=(
            ChunkPart(
                r2_key=f"{unremapped_key}.part000",
                part_index=0,
                sha256="0" * 64,
                stored_bytes=len(payload),
                license_class="open_academic_civic",
                quarantine_reason="MISLABELED_STATE",
                route="",
                source_group="votedatabase_cvr_mirror",
                source_trust="unverified_third_party_mirror",
                vendor_hint="",
            ),
        ),
        total_bytes=len(payload),
        remap_directive=None,
    )
    with pytest.raises(ValueError, match="quarantined CVR input"):
        _call(bad_part_q)
