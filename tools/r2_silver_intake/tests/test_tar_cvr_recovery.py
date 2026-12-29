"""Unit tests for safe bounded `.tar.gz` CVR bundle recovery and planted negative controls."""

from __future__ import annotations

import gzip
import io
import json
from pathlib import Path
import tarfile

import pytest

from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.tar_cvr_recovery import (
    _check_output_contests_pii,
    _iter_bounded_text_lines,
    _TarByteTracker,
    _validate_tar_member,
    aggregate_hart_tx_crystal_jbc_lines,
    is_hart_tx_crystal_jbc_rows,
    recover_tar_cvr_bundle,
)


def _build_tar_gz_bytes(
    members: list[tuple[str, bytes]],
    *,
    symlinks: list[tuple[str, str]] = (),
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for link_name, target in symlinks:
            linfo = tarfile.TarInfo(name=link_name)
            linfo.type = tarfile.SYMTYPE
            linfo.linkname = target
            tf.addfile(linfo)
    return buf.getvalue()


def test_dominion_json_tar_gz_two_pass_manifest_resolution_and_imagemask_strip(
    tmp_path: Path,
) -> None:
    """Verify Glenn-style Dominion JSON tar resolves manifests placed AFTER CvrExport files."""
    cvr_export = {
        "Version": "5.10.50.85",
        "Sessions": [
            {
                "TabulatorId": 1,
                "BatchId": 1,
                "RecordId": 1,
                "CountingGroupId": 1,
                "ImageMask": r"C:\NAS\Glenn\2024\ballot1.tif",
                "Original": {
                    "PrecinctPortionId": 10,
                    "Cards": [
                        {
                            "Id": 1,
                            "Contests": [
                                {
                                    "Id": 1,
                                    "Overvotes": 0,
                                    "Undervotes": 0,
                                    "Marks": [{"CandidateId": 1, "IsVote": True}],
                                }
                            ],
                        }
                    ],
                },
            },
            {
                "TabulatorId": 1,
                "BatchId": 1,
                "RecordId": 2,
                "CountingGroupId": 2,
                "Original": {
                    "PrecinctPortionId": 10,
                    "Cards": [
                        {
                            "Id": 1,
                            "Contests": [
                                {
                                    "Id": 1,
                                    "Overvotes": 0,
                                    "Undervotes": 1,
                                    "Marks": [],
                                }
                            ],
                        }
                    ],
                },
            },
        ],
    }
    # Deliberately place PrecinctPortionManifest & ElectionEventManifest AFTER CvrExport_0.json.
    tar_bytes = _build_tar_gz_bytes(
        [
            ("_bundle_manifest.json", json.dumps({"member_count": 6}).encode("utf-8")),
            ("Configuration.json", json.dumps({"Version": "5.10.50.85"}).encode("utf-8")),
            ("CvrExport_0.json", json.dumps(cvr_export).encode("utf-8")),
            (
                "ContestManifest.json",
                json.dumps({"List": [{"Id": 1, "Description": "President"}]}).encode("utf-8"),
            ),
            (
                "CandidateManifest.json",
                json.dumps({"List": [{"Id": 1, "Description": "Alice Candidate"}]}).encode("utf-8"),
            ),
            (
                "CountingGroupManifest.json",
                json.dumps(
                    {"List": [{"Id": 1, "Description": "Mail"}, {"Id": 2, "Description": "Polls"}]}
                ).encode("utf-8"),
            ),
            (
                "PrecinctPortionManifest.json",
                json.dumps({"List": [{"Id": 10, "Description": "Precinct 010"}]}).encode("utf-8"),
            ),
            (
                "ElectionEventManifest.json",
                json.dumps(
                    {"List": [{"Description": "Glenn County 2024 General", "Id": 1}]}
                ).encode("utf-8"),
            ),
        ]
    )
    tar_path = tmp_path / "2024_glenn_json_bundle.tar.gz"
    tar_path.write_bytes(tar_bytes)

    # Default fails closed on oracle-quarantined EXACT_INNER_DUPLICATE Glenn mirror key.
    glenn_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"
    with pytest.raises(ValueError, match="EXACT_INNER_DUPLICATE"):
        recover_tar_cvr_bundle(tar_path, source_r2_key=glenn_key)

    # Explicit recovery parity run (allow_quarantined=True) or fresh non-duplicate key succeeds.
    res = recover_tar_cvr_bundle(
        tar_path,
        source_r2_key=glenn_key,
        jurisdiction_name="Glenn County, CA",
        allow_quarantined=True,
    )
    assert res.bundle_kind == "dominion_json_tar"
    assert res.members_parsed == ("CvrExport_0.json",)
    assert res.total_votes == 2
    df = res.cvr_df
    assert tuple(df.columns) == CVR_CANONICAL_COLUMNS
    assert set(df["precinct_name"]) == {"Precinct 010"}
    assert set(df["contest_name"]) == {"President"}
    assert set(df["selection_name"]) == {"Alice Candidate", "UNDERVOTE"}
    assert set(df["ballot_type"]) == {"Mail", "Polls"}
    assert "C:\\NAS" not in df.to_json(orient="records")


def test_montgomery_tx_crystal_jbc_csv_tar_gz_skips_macos_junk_and_conserves_votes() -> None:
    """Verify Montgomery-style 2/4/5/7-col Crystal Reports Hart JBC CSV tar recovery."""
    csv_body = "\r\n".join(
        [
            '"March 1 Primary Election ED JBC","Votes by Precinct"',
            '"Contest Title","Candidate/Option"',
            '"President || D","Hillary Clinton","","9/8/2022  9:36:46AM","Page -1 of 1"',
            (
                '"March 1 Primary Election ED JBC","Votes by Precinct",'
                '"Justice, Supreme Court,|Place 3 || D","Mike Westergren","",'
                '"9/8/2022  9:36:46AM","Page -1 of 1"'
            ),
            (
                '"March 1 Primary Election ED JBC","Votes by Precinct",'
                '"Contest Title","Candidate/Option"'
            ),
            '"President || R","Ted Cruz","","9/8/2022  9:36:46AM","Page -1 of 1"',
            (
                '"March 1 Primary Election ED JBC","Votes by Precinct",'
                '"President || R","Write-in","Jane Writein",'
                '"9/8/2022  9:36:46AM","Page -1 of 1"'
            ),
            (
                '"March 1 Primary Election ED JBC","Votes by Precinct",'
                '"President || R","Undervote","",'
                '"9/8/2022  9:36:46AM","Page -1 of 1"'
            ),
        ]
    ).encode("utf-8")

    apple_double = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        "
    tar_bytes = _build_tar_gz_bytes(
        [
            ("._.", apple_double),
            ("./._Montgomery_2015_-_2022_CVRs_march2016ed.csv", apple_double),
            ("./Montgomery_2015_-_2022_CVRs_march2016ed.csv", csv_body),
        ]
    )

    assert is_hart_tx_crystal_jbc_rows(
        [
            ["March 1 Primary Election ED JBC", "Votes by Precinct"],
            ["Contest Title", "Candidate/Option"],
            ["President || D", "Hillary Clinton", "", "9/8/2022  9:36:46AM", "Page -1 of 1"],
        ]
    )

    res = recover_tar_cvr_bundle(
        tar_bytes,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz",
        jurisdiction_name="Montgomery County, TX",
    )
    assert res.bundle_kind == "delimited_csv_tar"
    assert res.members_parsed == ("Montgomery_2015_-_2022_CVRs_march2016ed.csv",)
    assert res.total_votes == 5
    df = res.cvr_df
    assert tuple(df.columns) == CVR_CANONICAL_COLUMNS
    assert set(df["vendor_format"]) == {"hart_tx_jbc_csv"}
    assert set(df["ballot_type"]) == {"Election Day"}
    assert set(df["election_label"]) == {"March 1 Primary Election ED JBC"}
    assert set(df["party"]) == {"D", "R"}
    assert "Justice, Supreme Court, Place 3" in set(df["contest_name"])
    assert int(df["is_writein"].sum()) == 1
    assert int(df["is_undervote"].sum()) == 1

    # Direct streaming helper also conserves votes cleanly.
    direct = aggregate_hart_tx_crystal_jbc_lines(
        csv_body.decode("utf-8").splitlines(),
        source_r2_key="raw/test/montgomery.csv",
    )
    assert int(direct["votes"].sum()) == 5


def test_montgomery_cp1252_midstream_accented_names_produce_zero_replacement_chars() -> None:
    """Mid-stream cp1252 Spanish accents decode cleanly without U+FFFD ODCS corruption."""
    csv_lines = [
        '"MARCH 3, 2020 PRIMARY ELECTIONS ED JBC","Votes by Precinct"',
        '"Contest Title","Candidate/Option"',
        '"President || D","Julián Castro","","9/8/2022  9:36:46AM","Page -1 of 1"',
        '"Railroad Commissioner || D","Chrysta Castañeda","","9/8/2022  9:36:46AM","Page -1 of 1"',
        (
            '"United States Senator || D","Annie \'Mamá\' Garcia","",'
            '"9/8/2022  9:36:46AM","Page -1 of 1"'
        ),
    ]
    tar_bytes = _build_tar_gz_bytes(
        [("montgomery_2020_cp1252.csv", "\r\n".join(csv_lines).encode("cp1252"))]
    )
    res = recover_tar_cvr_bundle(
        tar_bytes,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz",
        jurisdiction_name="Montgomery County, TX",
    )
    sels = set(res.cvr_df["selection_name"].astype(str))
    assert sels == {"Julián Castro", "Chrysta Castañeda", "Annie 'Mamá' Garcia"}
    assert all("\ufffd" not in s for s in sels)


@pytest.mark.parametrize(
    "bad_member_name",
    [
        "../evil.json",
        "subdir/../../etc/passwd",
        "/etc/passwd",
        "C:/Windows/evil.csv",
    ],
)
def test_planted_negative_control_path_traversal_blocked(bad_member_name: str) -> None:
    tar_bytes = _build_tar_gz_bytes([(bad_member_name, b'{"Sessions":[]}')])
    with pytest.raises(ValueError, match="Unsafe archive member path blocked"):
        recover_tar_cvr_bundle(
            tar_bytes,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/evil.tar.gz",
        )


def test_planted_negative_control_nul_byte_member_name_blocked() -> None:
    info = tarfile.TarInfo(name="good\x00evil.csv")
    info.size = 16
    with pytest.raises(ValueError, match="Unsafe archive member path blocked"):
        _validate_tar_member(
            info,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/evil.tar.gz",
            max_member_bytes=4096,
        )


def test_planted_negative_control_symlink_blocked() -> None:
    tar_bytes = _build_tar_gz_bytes(
        [("CvrExport_0.json", b'{"Sessions":[]}')],
        symlinks=[("escape_link.json", "/etc/passwd")],
    )
    with pytest.raises(ValueError, match="Unsafe tar member type blocked"):
        recover_tar_cvr_bundle(
            tar_bytes,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/symlink.tar.gz",
        )


def test_planted_negative_control_decompression_caps_enforced() -> None:
    # 1. Per-member cap exceeded.
    big_csv = (
        '"March 1 Primary Election ED JBC","Votes by Precinct"\n'
        '"Contest Title","Candidate/Option"\n'
        + ('"President || D","Hillary Clinton","","9/8/2022 9:36:46AM","Page -1 of 1"\n' * 80)
    ).encode("utf-8")
    tar_bytes = _build_tar_gz_bytes([("member.csv", big_csv)])
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        recover_tar_cvr_bundle(
            tar_bytes,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/big.tar.gz",
            max_member_bytes=512,
        )

    # 2. Total multi-member cap exceeded even when each individual member fits under member cap.
    small_chunk = (
        '"March 1 Primary Election ED JBC","Votes by Precinct"\n'
        '"Contest Title","Candidate/Option"\n'
        + ('"President || D","Hillary Clinton","","9/8/2022 9:36:46AM","Page -1 of 1"\n' * 10)
    ).encode("utf-8")
    multi_tar = _build_tar_gz_bytes(
        [(f"part_{i}.csv", small_chunk) for i in range(5)],
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        recover_tar_cvr_bundle(
            multi_tar,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/multi.tar.gz",
            max_member_bytes=len(small_chunk) + 128,
            max_total_bytes=len(small_chunk) * 2,
        )

    # 3. Inner .csv.gz decompression bomb inside tar exceeds cap fail-closed.
    bomb_inner = gzip.compress(b"A,B\n" + (b"1,2\n" * 20_000))
    bomb_tar = _build_tar_gz_bytes([("bomb.csv.gz", bomb_inner)])
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        recover_tar_cvr_bundle(
            bomb_tar,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/bomb.tar.gz",
            max_member_bytes=4096,
            max_total_bytes=4096,
        )


def test_planted_negative_control_pii_in_json_and_csv_members_fails_closed() -> None:
    # 1. Dominion JSON containing voter PII key fails closed.
    pii_json = json.dumps({"Sessions": [{"VoterName": "Jane Voter", "SSN": "123-45-6789"}]}).encode(
        "utf-8"
    )
    tar_json_pii = _build_tar_gz_bytes([("CvrExport_0.json", pii_json)])
    with pytest.raises(ValueError, match="pii|PII|forbidden|SSN|VoterName"):
        recover_tar_cvr_bundle(
            tar_json_pii,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pii_json.tar.gz",
        )

    # 2. CSV member containing voter_id / dob header fails closed.
    pii_csv = b"voter_id,dob,precinct,President\nV123,1980-01-01,P1,Alice\n"
    tar_csv_pii = _build_tar_gz_bytes([("county_cvr.csv", pii_csv)])
    with pytest.raises(ValueError, match="pii_col_gate"):
        recover_tar_cvr_bundle(
            tar_csv_pii,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/pii_csv.tar.gz",
        )

    # 3. Hard-blocked member filename (voter_roll.csv) smuggled inside tar fails closed.
    tar_voter_roll = _build_tar_gz_bytes([("voter_roll_2024.csv", b"county,votes\nAda,10\n")])
    with pytest.raises(ValueError, match="pii_hard_blocked_tar_member"):
        recover_tar_cvr_bundle(
            tar_voter_roll,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/smuggled.tar.gz",
        )


def test_planted_negative_control_banner_row1_pii_tsv_gt80_ssn_and_output_contests() -> None:
    import pandas as pd

    # (a) 1-row banner + row-1 PII headers (comma-delimited).
    banner_pii_csv = (
        "County General Election Official Cast Vote Record\n"
        "voter_id,dob,first_name,last_name,precinct,President\n"
        "V100,1985-05-05,Jane,Voter,P1,Alice\n"
    ).encode("utf-8")
    with pytest.raises(ValueError, match="pii_col_gate"):
        recover_tar_cvr_bundle(
            _build_tar_gz_bytes([("banner_pii.csv", banner_pii_csv)]),
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/banner_pii.tar.gz",
        )

    # (b) >80-char TSV header line (must sniff '\t' before splitting and never drop >80 chars).
    tsv_header = (
        "voter_id\tdob\tssn\tfirst_name\tlast_name\tresidential_address\t"
        "precinct\tballot_style\tPresident\tGovernor"
    )
    assert len(tsv_header) > 80
    tsv_pii = (
        f"{tsv_header}\nV100\t1985-05-05\t123-45-6789\tJane\tVoter\t123 Main St\tP1\tS1\tA\tB\n"
    ).encode("utf-8")
    with pytest.raises(ValueError, match="pii_col_gate"):
        recover_tar_cvr_bundle(
            _build_tar_gz_bytes([("wide_pii.tsv", tsv_pii)]),
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/wide_pii.tar.gz",
        )

    # (c) Clean headers but embedded SSN in row values fails closed.
    ssn_csv = ("Precinct,Ballot Style,President,Notes\nP1,Mail,Alice,Ref 123-45-6789\n").encode(
        "utf-8"
    )
    with pytest.raises(ValueError, match="pii_col_gate"):
        recover_tar_cvr_bundle(
            _build_tar_gz_bytes([("embedded_ssn.csv", ssn_csv)]),
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/embedded_ssn.tar.gz",
        )

    # (d) Final output contest_name PII check fails closed if a PII header survives into df.
    tainted_df = pd.DataFrame({"contest_name": ["President", "voter_id", "dob"]})
    with pytest.raises(ValueError, match="pii_col_gate.*contest_name"):
        _check_output_contests_pii(
            tainted_df,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/tainted.tar.gz",
            member_name="tainted.csv",
        )


def test_planted_negative_control_tar_bomb_appledouble_skipped_bins_and_nonzero_dir() -> None:
    # (a) Oversized macOS AppleDouble ._apple_bomb.csv must fail closed before junk skip.
    apple_bomb = _build_tar_gz_bytes([("._apple_bomb.csv", b"X" * 2048)])
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        recover_tar_cvr_bundle(
            apple_bomb,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/apple_bomb.tar.gz",
            max_member_bytes=512,
        )

    # (b) Cumulative skipped .bin members exceeding max_total_bytes must fail closed.
    skipped_bins = _build_tar_gz_bytes(
        [
            ("junk_0.bin", b"A" * 400),
            ("junk_1.bin", b"B" * 400),
            ("junk_2.bin", b"C" * 400),
            ("valid.csv", b'"Contest Title","Candidate/Option"\n'),
        ]
    )
    with pytest.raises(ValueError, match="decompression_limit_exceeded"):
        recover_tar_cvr_bundle(
            skipped_bins,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/bin_bomb.tar.gz",
            max_member_bytes=1024,
            max_total_bytes=1000,
        )

    # (c) Directory TarInfo with non-zero size fails closed.
    dir_info = tarfile.TarInfo(name="weird_dir/")
    dir_info.type = tarfile.DIRTYPE
    dir_info.size = 128
    with pytest.raises(ValueError, match="Unsafe tar directory member with non-zero size"):
        _validate_tar_member(
            dir_info,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/dir_bomb.tar.gz",
            max_member_bytes=4096,
        )


def test_planted_negative_control_allow_quarantined_never_bypasses_license_or_hard_block() -> None:
    tar_bytes = _build_tar_gz_bytes([("CvrExport_0.json", b'{"Sessions":[]}')])
    with pytest.raises(ValueError, match="PII-restricted CVR"):
        recover_tar_cvr_bundle(
            tar_bytes,
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz",
            license_class=PRIVATE_RESTRICTED_LICENSE,
            enforce_license_gate=True,
            allow_quarantined=True,
        )
    with pytest.raises(ValueError, match="hard-blocked PII path"):
        recover_tar_cvr_bundle(
            tar_bytes,
            source_r2_key="raw/fetched-tier-bc/tier5_county_tx/voter_roll_2024.tar.gz",
            allow_quarantined=True,
        )


def test_utf16le_bom_uncompressed_csv_in_tar_gz_recovers_cleanly() -> None:
    csv_text = (
        '"March 1 Primary Election ED JBC","Votes by Precinct"\r\n'
        '"Contest Title","Candidate/Option"\r\n'
        '"President || D","Hillary Clinton","","9/8/2022  9:36:46AM","Page -1 of 1"\r\n'
        '"March 1 Primary Election ED JBC","Votes by Precinct",'
        '"President || R","Ted Cruz","","9/8/2022  9:36:46AM","Page -1 of 1"\r\n'
    )
    utf16_bytes = csv_text.encode("utf-16")  # includes UTF-16LE BOM
    res = recover_tar_cvr_bundle(
        _build_tar_gz_bytes([("utf16_montgomery.csv", utf16_bytes)]),
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/utf16_test.tar.gz",
        jurisdiction_name="Montgomery County, TX",
    )
    assert res.total_votes == 2
    assert set(res.cvr_df["selection_name"]) == {"Hillary Clinton", "Ted Cruz"}


def test_iter_bounded_text_lines_preserves_multibyte_utf8_and_crlf_across_chunk_boundaries() -> (
    None
):
    """Multi-byte UTF-8 chars and CRLF sequences split across chunks decode cleanly."""
    line1 = b"0123456789abcde\r\n"  # byte 15 is '\r', byte 16 is '\n'
    line2 = (b"A" * 14) + "ñ".encode() + b"X\r\n"  # 'ñ' spans bytes 31..32
    line3 = "Julián Castro\r\n".encode()
    payload = line1 + line2 + line3
    assert payload[15:17] == b"\r\n"
    assert payload[31:33] == "ñ".encode()

    tracker = _TarByteTracker(max_member_bytes=4096, max_total_bytes=4096)
    lines = list(
        _iter_bounded_text_lines(
            io.BytesIO(payload),
            member_name="boundary.csv",
            tracker=tracker,
            chunk_size=16,
        )
    )
    assert lines == ["0123456789abcde\r\n", ("A" * 14) + "ñX\r\n", "Julián Castro\r\n"]
    assert all("\ufffd" not in ln for ln in lines)

    # End-to-end check across the real 262_144-byte streaming boundary in recover_tar_cvr_bundle.
    header = (
        b'"March 1 Primary Election ED JBC","Votes by Precinct"\r\n'
        b'"Contest Title","Candidate/Option"\r\n'
    )
    pad_row = b'"President || D","Voter Row","","9/8/2022  9:36:46AM","Page -1 of 1"\r\n'
    n_pad = (262_144 - len(header)) // len(pad_row)
    body = header + (pad_row * n_pad)
    prefix_row = b'"President || D","'
    suffix_row = b'","","9/8/2022  9:36:46AM","Page -1 of 1"\r\n'
    rem = 262_144 - len(body)
    if rem <= len(prefix_row) + len(suffix_row):
        body = body[: -len(pad_row)]
        rem = 262_144 - len(body)
    fill_len = rem - len(prefix_row) - len(suffix_row) + 1
    boundary_row = prefix_row + (b"B" * fill_len) + suffix_row
    tail_row = (
        '"Railroad Commissioner || D","Chrysta Castañeda","",'
        '"9/8/2022  9:36:46AM","Page -1 of 1"\r\n'
    ).encode()
    full_body = body + boundary_row + tail_row
    assert full_body[262_143:262_145] == b"\r\n"
    res = recover_tar_cvr_bundle(
        _build_tar_gz_bytes([("boundary_256k.csv", full_body)]),
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/boundary_256k.tar.gz",
        jurisdiction_name="Montgomery County, TX",
    )
    assert "Chrysta Castañeda" in set(res.cvr_df["selection_name"])
    assert all("\ufffd" not in s for s in res.cvr_df["selection_name"].astype(str))
