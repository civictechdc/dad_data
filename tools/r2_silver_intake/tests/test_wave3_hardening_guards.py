"""Planted negative-control guards for sesw4dd-f9g3 and sesfdd-p78l."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
from pathlib import Path
import random
import tarfile
from typing import Any
import zipfile

import pandas as pd
import pytest

from r2_silver_intake.cli import HEX_MD5_RE, HEX_SHA256_RE, R2ObjectInfo, StreamVerificationResult
from r2_silver_intake.cli import normalize_r2_json_and_rescues as jnr_mod
from r2_silver_intake.cli.normalize_r2_archives import _extract_wy_dem_ballots_from_tar
from r2_silver_intake.cli.normalize_r2_chunked import (
    ChunkedArchive,
    _parse_cvr_file_path,
    _process_mixed_archive_members,
    _stream_cvr_tar_path,
    _stream_cvr_zip_path,
)
from r2_silver_intake.cli.normalize_r2_silver import _gunzip_if_needed
from r2_silver_intake.cli.reconcile_raw_archive import reconcile_raw_archive, verify_reconciliation
from r2_silver_intake.compression_utils import (
    decompress_bytes_if_needed,
    read_decompressed_head,
    try_decompress_bytes,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    _CUMULATIVE_CONTEST_RE,
    _RCV_CONTEST_RE,
    accumulate_dominion_json_cvr_into,
    aggregate_cvr_zip_bytes,
    assert_cvr_source_allowed,
)
from r2_silver_intake.intake.json_pii_scan import (
    detect_recursive_json_pii_keys,
    normalize_r2_key_path,
)
from r2_silver_intake.intake.oracle import (
    KNOWN_DUPLICATE_MIRROR_KEYS,
    KNOWN_ENCRYPTED_ARCHIVE_KEYS,
    KNOWN_MANUAL_REVIEW_GATES,
    lookup_known_encrypted_archive_entry,
    lookup_known_mirror_entry,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.overrides import IntakeOverride, match_intake_override
from r2_silver_intake.intake.pii_policy import (
    check_catalog_record_pii_gate,
    classify_pii_columns,
    is_path_hard_blocked,
)
from r2_silver_intake.intake.schema_probe import _sniff_json, probe_bytes_sample
from r2_silver_intake.io_utils import decode_text_bytes


def _dominion_cvr_doc(*, extra_mark_fields: dict[str, Any] | None = None) -> dict[str, Any]:
    mark: dict[str, Any] = {"CandidateId": "10", "IsVote": True, "Rank": 1}
    if extra_mark_fields:
        mark.update(extra_mark_fields)
    return {
        "Version": "5.10",
        "ElectionId": "GEN2024",
        "Sessions": [
            {
                "TabulatorId": "1",
                "BatchId": "1",
                "RecordId": "1",
                "CountingGroupId": "1",
                "IsCurrent": True,
                "Original": {
                    "Cards": [
                        {
                            "PrecinctPortionId": "P1",
                            "Contests": [
                                {
                                    "Id": "C1",
                                    "Description": "Mayor_RCV_Rank_2",
                                    "Overvotes": 0,
                                    "Undervotes": 0,
                                    "Marks": [mark],
                                }
                            ],
                        }
                    ]
                },
            }
        ],
    }


def test_backslash_r2_keys_match_forward_slash_across_shared_authorities() -> None:
    """Backslash-delimited R2 keys never bypass oracle, override, PII policy, or CVR gates."""
    gate_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))
    gate_bs = gate_key.replace("/", "\\")
    assert normalize_r2_key_path(gate_bs) == gate_key
    assert (
        lookup_known_mirror_entry(gate_bs, KNOWN_MANUAL_REVIEW_GATES)
        == (KNOWN_MANUAL_REVIEW_GATES[gate_key])
    )
    assert (
        lookup_known_mirror_entry(f"{gate_bs}.part000", KNOWN_MANUAL_REVIEW_GATES)
        == (KNOWN_MANUAL_REVIEW_GATES[gate_key])
    )
    assert lookup_mirror_quarantine_or_remap(gate_bs) == lookup_mirror_quarantine_or_remap(gate_key)

    enc_key = next(iter(KNOWN_ENCRYPTED_ARCHIVE_KEYS))
    enc_bs = enc_key.replace("/", "\\")
    assert lookup_known_encrypted_archive_entry(enc_bs) == lookup_known_encrypted_archive_entry(
        enc_key
    )

    dup_key = next(iter(KNOWN_DUPLICATE_MIRROR_KEYS))
    assert lookup_mirror_quarantine_or_remap(dup_key.replace("/", "\\")) == (
        lookup_mirror_quarantine_or_remap(dup_key)
    )

    overrides = (
        IntakeOverride(
            reason="superseded",
            match_r2_key="raw/ca/old_results.csv",
            format="superseded_skip",
        ),
        IntakeOverride(
            reason="glob_remap",
            match_glob="raw/tx/2024/*.zip",
            remap_route="cvr_canonical",
        ),
    )
    assert match_intake_override(r"raw\ca\old_results.csv", overrides) == overrides[0]
    assert match_intake_override(r"raw\tx\2024\county.zip", overrides) == overrides[1]

    assert is_path_hard_blocked(r"raw\nc\voter_roll_2024.csv") is not None
    assert is_path_hard_blocked("raw/nc/ok.csv", source_group=r"raw\vrdb") is not None
    assert (
        is_path_hard_blocked("raw/nc/ok.csv", allowlist_key=r"inner\provisional_list.csv")
        is not None
    )
    pol = classify_pii_columns(["County", "Votes"], r2_key=r"raw\nc\voter_roll_2024.csv")
    assert pol["admissible"] is False
    ok, reason = check_catalog_record_pii_gate(
        {"r2_key": r"raw\nc\voter_roll_2024.csv", "columns_json": '["County", "Votes"]'}
    )
    assert ok is False and "blocked_path:" in reason

    with pytest.raises(ValueError, match="Refusing manual-review gated key"):
        assert_cvr_source_allowed(gate_bs, license_class="open", quarantine_reason="")
    with pytest.raises(ValueError, match="Refusing audit-quarantined key"):
        assert_cvr_source_allowed(
            r"raw\ca\audit_flagged.zip.part000",
            license_class="open",
            quarantine_reason="",
            extra_quarantine_keys={"raw/ca/audit_flagged.zip": "pii_detected"},
        )
    with pytest.raises(ValueError, match="Refusing audit-quarantined key"):
        assert_cvr_source_allowed(
            "raw/ca/audit_flagged.zip",
            license_class="open",
            quarantine_reason="",
            extra_quarantine_keys={r"raw\ca\audit_flagged.zip": "pii_detected"},
        )


def test_recursive_json_pii_scan_and_clean_dominion_control() -> None:
    """Nested voter PII inside Dominion JSON CVRs is detected and clean docs stay clean."""
    clean_doc = _dominion_cvr_doc()
    clean_bytes = json.dumps(clean_doc).encode("utf-8")
    assert detect_recursive_json_pii_keys(clean_doc) == []
    clean_keys, clean_vendor = _sniff_json(clean_bytes.decode("utf-8"))
    assert clean_vendor == "dominion_json_cvr"
    assert "Marks" in clean_keys
    clean_probe = probe_bytes_sample(clean_bytes, r2_key="raw/ca/clean_cvr.json", sha256="a" * 64)
    assert json.loads(clean_probe.pii_columns_json) == []

    # Clean Dominion doc accumulates normally (plain, gzip, and bz2).
    for encoded in (clean_bytes, gzip.compress(clean_bytes), bz2.compress(clean_bytes)):
        from collections import Counter, defaultdict

        counts: Counter[Any] = Counter()
        ranks: dict[str, set[int]] = defaultdict(set)
        accumulate_dominion_json_cvr_into(encoded, counts, ranks)
        assert sum(counts.values()) == 1

    # Planted nested PII in Sessions/Original/Cards/Contests/Marks.
    pii_fields = {
        "VoterName": "Jane Doe",
        "SSN": "123-45-6789",
        "DateOfBirth": "1980-01-02",
        "VoterAddress": "123 Main St",
    }
    dirty_doc = _dominion_cvr_doc(extra_mark_fields=pii_fields)
    dirty_bytes = json.dumps(dirty_doc).encode("utf-8")
    dirty_hits = detect_recursive_json_pii_keys(dirty_doc)
    assert {"VoterName", "SSN", "DateOfBirth", "VoterAddress"}.issubset(dirty_hits)

    sniffed_keys, sniffed_vendor = _sniff_json(dirty_bytes.decode("utf-8"))
    assert sniffed_vendor == "dominion_json_cvr"
    assert {"VoterName", "SSN", "DateOfBirth", "VoterAddress"}.issubset(sniffed_keys)

    dirty_probe = probe_bytes_sample(dirty_bytes, r2_key="raw/ca/dirty_cvr.json", sha256="b" * 64)
    probe_pii = set(json.loads(dirty_probe.pii_columns_json))
    assert {"VoterName", "SSN", "DateOfBirth", "VoterAddress"}.issubset(probe_pii)
    assert dirty_probe.route == "quarantine_pii_restricted"

    # Truncated JSON past 8 KiB still catches PII via widened regex peek.
    pad = " " * 9000
    trunc = (
        '{"Version":"5.10","Sessions":['
        + pad
        + '{"Original":{"Marks":[{"VoterName":"X","SSN":"000-00-0000"'
    )
    trunc_keys, trunc_vendor = _sniff_json(trunc)
    assert trunc_vendor == "dominion_json_cvr"
    assert {"VoterName", "SSN"}.issubset(trunc_keys)

    # Direct Dominion parser refuses plain, gzip, and bz2 nested PII.
    for payload in (dirty_bytes, gzip.compress(dirty_bytes), bz2.compress(dirty_bytes)):
        from collections import Counter, defaultdict

        with pytest.raises(ValueError, match="(?i)refusing.*pii"):
            accumulate_dominion_json_cvr_into(payload, Counter(), defaultdict(set))


def test_nested_zip_and_tar_reraise_dominion_pii_errors(tmp_path: Path) -> None:
    """Nested ZIP/tar CVR loops must re-raise PII ValueErrors instead of swallowing them."""
    dirty_bytes = json.dumps(
        _dominion_cvr_doc(extra_mark_fields={"VoterName": "Jane Doe", "SSN": "123-45-6789"})
    ).encode("utf-8")

    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as izf:
        izf.writestr("CvrExport_0001.json", dirty_bytes)
    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w", compression=zipfile.ZIP_DEFLATED) as ozf:
        ozf.writestr("nested.zip", inner_buf.getvalue())

    with pytest.raises(ValueError, match="(?i)refusing.*pii"):
        aggregate_cvr_zip_bytes(
            outer_buf.getvalue(),
            source_r2_key="raw/ca/outer.zip",
            vendor_format="dominion_json_cvr",
            source_sha256="c" * 64,
        )

    outer_path = tmp_path / "outer.zip"
    outer_path.write_bytes(outer_buf.getvalue())
    with pytest.raises(ValueError, match="(?i)refusing.*pii"):
        _stream_cvr_zip_path(
            outer_path,
            source_r2_key="raw/ca/outer.zip",
            source_sha256="c" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path,
            skipped_members=[],
            member_stats={},
        )

    tar_path = tmp_path / "dirty_dom.tar"
    with tarfile.open(tar_path, "w") as tf:
        ti = tarfile.TarInfo(name="CvrExport_0001.json.bz2")
        bz_dirty = bz2.compress(dirty_bytes)
        ti.size = len(bz_dirty)
        tf.addfile(ti, io.BytesIO(bz_dirty))
    with pytest.raises(ValueError, match="(?i)refusing.*pii"):
        _stream_cvr_tar_path(
            tar_path,
            source_r2_key="raw/ca/dirty_dom.tar",
            source_sha256="d" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path,
        )


def test_rcv_and_cumulative_regex_word_boundaries() -> None:
    """Underscore-delimited RCV labels match without false hits inside ordinary names."""
    assert _RCV_CONTEST_RE.search("Mayor_RCV_Rank_2") is not None
    assert _RCV_CONTEST_RE.search("City_Ranked_Choice") is not None
    assert _RCV_CONTEST_RE.search("Frank Smith") is None
    assert _RCV_CONTEST_RE.search("Cranky") is None
    assert _CUMULATIVE_CONTEST_RE.search("Council_Cumulative_Vote") is not None
    assert _CUMULATIVE_CONTEST_RE.search("Uncumulative") is None


def test_hex_regexes_reject_trailing_newline_and_null_json_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HEX_MD5_RE/HEX_SHA256_RE reject trailing newlines; explicit JSON nulls do not crash."""
    md5_ok = "a" * 32
    sha_ok = "b" * 64
    assert HEX_MD5_RE.match(md5_ok) and HEX_MD5_RE.fullmatch(md5_ok)
    assert HEX_SHA256_RE.match(sha_ok) and HEX_SHA256_RE.fullmatch(sha_ok)
    for bad_md5 in (f"{md5_ok}\n", md5_ok.upper(), md5_ok[:-1]):
        assert HEX_MD5_RE.match(bad_md5) is None
        assert HEX_MD5_RE.fullmatch(bad_md5) is None
    for bad_sha in (f"{sha_ok}\n", sha_ok.upper(), sha_ok[:-1]):
        assert HEX_SHA256_RE.match(bad_sha) is None
        assert HEX_SHA256_RE.fullmatch(bad_sha) is None

    ctrl_key = "manifests/raw_fetch_report.json"
    data_key = "raw/fetched-tier-bc/tier2_test/data.csv"
    data_bytes = b"a,b\n1,2\n"
    data_sha = hashlib.sha256(data_bytes).hexdigest()
    data_md5 = hashlib.md5(data_bytes).hexdigest()
    live = [
        R2ObjectInfo(key=ctrl_key, size=10, etag="1" * 32),
        R2ObjectInfo(key=data_key, size=len(data_bytes), etag=data_md5),
    ]
    manifest = {
        "objects": [
            {
                "r2_key": data_key,
                "bytes": len(data_bytes),
                "etag": data_md5,
                "sha256": data_sha,
                "md5": data_md5,
            }
        ],
        "summary": {
            "excluded_control_plane_keys": [ctrl_key],
            "excluded_control_plane_objects": {ctrl_key: None},
        },
    }
    ver = verify_reconciliation(
        manifest=manifest,
        live_objects=live,
        require_exact_control_plane_bytes=False,
    )
    assert ver["manifest_data_objects"] == 1

    # Explicit null entries in existing manifest do not crash reconcile_raw_archive.
    old_man = tmp_path / "old_manifest.json"
    old_man.write_text(
        json.dumps(
            {"objects": [{"r2_key": data_key, "bytes": len(data_bytes), "sha256": data_sha}]}
        ),
        encoding="utf-8",
    )
    res_man, _, _ = reconcile_raw_archive(
        live_objects=live,
        stream_fetcher=lambda k, sz, et, off: StreamVerificationResult(
            key=k, size=len(data_bytes), sha256=data_sha, md5=data_md5, etag=data_md5
        ),
        existing_manifest_path=old_man,
        max_workers=1,
    )
    assert res_man["summary"]["total_files"] == 1

    # Explicit null phase report in normalize_r2_json_and_rescues.main does not crash.
    cat_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame([{"r2_key": data_key, "route": "quarantine_pii_restricted"}]).to_parquet(cat_path)
    stage_dir = tmp_path / "stage"
    monkeypatch.setattr(jnr_mod, "assert_disk_headroom", lambda *a, **kw: None)
    monkeypatch.setattr(jnr_mod, "load_r2_token", lambda **kw: "fake")
    monkeypatch.setattr(jnr_mod, "run_phase_b_pii_rescues", lambda *a, **kw: None)
    rc = jnr_mod.main(
        [
            "--schema-catalog",
            str(cat_path),
            "--stage-dir",
            str(stage_dir),
            "--phases",
            "b",
        ]
    )
    assert rc == 0
    out_cat = json.loads((stage_dir / "silver_catalog_wave4c.v1.json").read_text(encoding="utf-8"))
    assert out_cat["still_quarantined_pii"] == []
    assert out_cat["summary"]["total_silver_parquets"] == 0


def test_large_csv_gz_over_16kib_probes_and_ingests_mixed_archive(tmp_path: Path) -> None:
    """Valid .csv.gz > 16 KiB compressed streams cleanly without truncated EOFError."""
    rng = random.Random(42)
    lines = ["county,precinct,contest,votes"]
    for i in range(2500):
        tok = f"{rng.getrandbits(48):012x}"
        lines.append(f"County_{i % 7},P_{tok},Governor,{rng.randint(1, 500)}")
    raw_csv = ("\n".join(lines) + "\n").encode("utf-8")
    gz_bytes = gzip.compress(raw_csv, compresslevel=9)
    bz_bytes = bz2.compress(raw_csv, compresslevel=9)
    assert len(gz_bytes) > 16_384
    assert len(bz_bytes) > 16_384

    gz_path = tmp_path / "large.csv.gz"
    gz_path.write_bytes(gz_bytes)
    bz_path = tmp_path / "large.csv.bz2"
    bz_path.write_bytes(bz_bytes)
    assert read_decompressed_head(gz_path, 16_384) == raw_csv[:16_384]
    assert read_decompressed_head(bz_path, 16_384) == raw_csv[:16_384]

    tar_path = tmp_path / "mixed_large_gz.tar"
    with tarfile.open(tar_path, "w") as tf:
        ti = tarfile.TarInfo(name="results_big.csv.gz")
        ti.size = len(gz_bytes)
        tf.addfile(ti, io.BytesIO(gz_bytes))

    archive = ChunkedArchive(
        base_key="raw/test/mixed_large_gz.tar",
        slug="mixed_large_gz",
        category="mixed",
        source_group="test_mixed",
        source_trust="unverified_third_party_mirror",
        parts=(),
        total_bytes=tar_path.stat().st_size,
    )
    res = _process_mixed_archive_members(
        archive,
        tar_path,
        hashlib.sha256(tar_path.read_bytes()).hexdigest(),
        tab_prefix="chk_tab",
        cvr_prefix="chk_cvr",
        gis_prefix="chk_gis",
        pdf_prefix=None,
        pdf_accumulator=None,
        tmp_root=tmp_path,
        stage_dir=tmp_path / "stage",
        client=None,
        bucket="test-bucket",
        upload=False,
        keep_local=True,
    )
    assert res["processed_members"] == 1
    assert res["skipped_members"] == 0
    assert res["skipped_members_by_reason"] == {}
    tab_pqs = list((tmp_path / "stage" / "silver" / "v1" / "tabular").glob("*.parquet"))
    assert len(tab_pqs) == 1
    assert len(pd.read_parquet(tab_pqs[0])) == 2500


def test_corrupt_gzip_and_bz2_handling_across_archive_and_parser_seams(tmp_path: Path) -> None:
    """Corrupt/truncated gzip and bz2 classify cleanly or fail closed across all 5 seams."""
    bad_gz = b"\x1f\x8b\x08\x00corrupt"
    bad_bz = b"BZh9corrupt"
    trunc_bz = b"BZh91AY&SY"

    for payload in (bad_gz, bad_bz, trunc_bz):
        assert try_decompress_bytes(payload) is None
        with pytest.raises(ValueError, match="corrupt_compressed_text"):
            decode_text_bytes(payload)
        with pytest.raises((OSError, EOFError, ValueError)):
            decompress_bytes_if_needed(payload)
        with pytest.raises((OSError, EOFError, ValueError)):
            _gunzip_if_needed(payload)

    # Valid bz2 works in decode_text_bytes, _gunzip_if_needed, and _parse_cvr_file_path.
    csv_txt = "County,Votes\nWake,42\n"
    assert decode_text_bytes(bz2.compress(csv_txt.encode("utf-8"))) == csv_txt
    assert _gunzip_if_needed(bz2.compress(csv_txt.encode("utf-8"))) == csv_txt.encode("utf-8")

    dom_bz = tmp_path / "cvr.json.bz2"
    dom_bz.write_bytes(bz2.compress(json.dumps(_dominion_cvr_doc()).encode("utf-8")))
    dom_df = _parse_cvr_file_path(
        dom_bz,
        declared_name="cvr.json.bz2",
        source_r2_key="raw/ca/cvr.json.bz2",
        source_sha256="e" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_path,
    )
    assert int(dom_df["votes"].sum()) == 1

    xml_body = (
        b"<CastVoteRecords><CastVoteRecord><Contest>Mayor</Contest>"
        b"<Selection>Alice</Selection></CastVoteRecord></CastVoteRecords>"
    )
    xml_bz = tmp_path / "cvr.xml.bz2"
    xml_bz.write_bytes(bz2.compress(xml_body))
    assert isinstance(
        _parse_cvr_file_path(
            xml_bz,
            declared_name="cvr.xml.bz2",
            source_r2_key="raw/ca/cvr.xml.bz2",
            source_sha256="f" * 64,
            source_trust="unverified_third_party_mirror",
            tmp_root=tmp_path,
        ),
        pd.DataFrame,
    )

    # Corrupt/truncated bz2 + gzip inside _stream_cvr_zip_path -> corrupt_zip_member, sibling kept.
    zpath = tmp_path / "mixed_corrupt_bz_gz.zip"
    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bad_corrupt.json.bz2", bad_bz)
        zf.writestr("bad_trunc.xml.bz2", trunc_bz)
        zf.writestr("bad_gz.json.gz", bad_gz)
        zf.writestr("good.csv", "Cast Vote Record,Precinct,President\n1,P1,Alice\n")

    skipped: list[dict[str, Any]] = []
    df_zip = _stream_cvr_zip_path(
        zpath,
        source_r2_key="raw/test/mixed_corrupt_bz_gz.zip",
        source_sha256="1" * 64,
        source_trust="unverified_third_party_mirror",
        tmp_root=tmp_path,
        skipped_members=skipped,
        member_stats={},
    )
    assert int(df_zip["votes"].sum()) == 1
    assert {s["member"] for s in skipped} == {
        "bad_corrupt.json.bz2",
        "bad_trunc.xml.bz2",
        "bad_gz.json.gz",
    }
    assert all(str(s["reason"]).startswith("corrupt_zip_member:") for s in skipped)

    # Corrupt bz2/gzip members inside _extract_wy_dem_ballots_from_tar do not abort valid sibling.
    wy_tar = tmp_path / "rcv_report_WY_dem_2020_corrupt.tar"
    valid_ballots = json.dumps(
        {"ballots": [{"id": "b1", "votes": ["Joe Biden", "Bernie Sanders"]}]}
    ).encode("utf-8")
    with tarfile.open(wy_tar, "w") as tf:
        for name, data in (
            ("01/corrupt.json.bz2", bad_bz),
            ("02/trunc.json.bz2", trunc_bz),
            ("03/corrupt.json.gz", bad_gz),
            ("04/ballots.json", valid_ballots),
        ):
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    wy_df, _, _ = _extract_wy_dem_ballots_from_tar(
        wy_tar,
        source_r2_key="raw/fetched-tier-bc/wy/cvr_rcv_mirror/rcv_report_WY_dem_2020_corrupt.tar",
        source_sha256="2" * 64,
        source_trust="unverified_third_party_mirror",
    )
    assert not wy_df.empty
    assert int(wy_df["votes"].sum()) == 2
