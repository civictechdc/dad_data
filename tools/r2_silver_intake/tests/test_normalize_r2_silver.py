"""Offline unit tests for streaming DRY Silver normalizer (normalize_r2_silver.py)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pandas as pd

from r2_silver_intake.cli.normalize_r2_silver import (
    run_cvr_family,
    run_enr_family,
    run_geojson_family,
    run_tabular_cluster_family,
)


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
        raw = json.dumps(payload).encode("utf-8")
        return raw


def test_silver_normalizer_enforces_quarantine_pii_conservation_and_subtotals(
    tmp_path: Path,
) -> None:
    az_payload = json.dumps(
        [
            {
                "CountyName": "Apache",
                "StateContestMatchId": 100,
                "ContestName": "Governor",
                "ChoiceMatchId": 1,
                "ChoiceName": "Jane Doe (DEM)",
                "ChoiceTotalVotes": 420,
            }
        ]
    ).encode("utf-8")
    geo_payload = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "id": "p1",
                    "geometry": {"type": "Point", "coordinates": [-121.3, 44.0]},
                    "properties": {"site": "Main Library"},
                }
            ],
        }
    ).encode("utf-8")
    good_csv = b"county,precinct,votes\nAda,P1,10\nTotal,,10\n"
    pii_csv = b"voter_id,first_name,precinct,votes\n999,Jane,P1,1\n"
    macomb_jsonl = gzip.compress(
        (
            json.dumps(
                {
                    "_record_type": "event_header",
                    "election_date": "2025-05-06",
                    "contests": [
                        {
                            "id": "1",
                            "name": "Prop A",
                            "candidates": [{"id": "10", "displayName": "Yes", "isWriteIn": False}],
                        }
                    ],
                }
            )
            + "\n"
            + json.dumps(
                {
                    "id": 1,
                    "isAdjudicated": False,
                    "votes": [{"contestId": 1, "votedFor": [{"candidateInContest": {"id": 10}}]}],
                }
            )
            + "\n"
        ).encode("utf-8")
    )

    blobs = {
        "raw/az/all_county.json.gz": gzip.compress(az_payload),
        "raw/or/dropboxes.geojson": geo_payload,
        "raw/id/results.csv": good_csv,
        "raw/fl/leaked_voters.csv": pii_csv,
        "raw/tier22c/macomb_event89.jsonl.gz": macomb_jsonl,
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz": b"bad",
    }
    client = _FakeR2Client(blobs)

    # 1. ENR family
    enr_rep = run_enr_family(
        [
            {
                "r2_key": "raw/az/all_county.json.gz",
                "sha256": "1" * 64,
                "stored_bytes": len(blobs["raw/az/all_county.json.gz"]),
                "route": "json_enr",
                "vendor_hint": "az_cdn_json",
                "license_class": "public_domain_state",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=True,
        keep_local=True,
        extra_quarantine={},
    )
    assert enr_rep["processed_files"] == 1
    assert enr_rep["conservation_mismatch_files"] == 0
    assert "silver/v1/enr/election_results_canonical.parquet" in client.uploaded_files

    # 2. GeoJSON family
    geo_rep = run_geojson_family(
        [
            {
                "r2_key": "raw/or/dropboxes.geojson",
                "sha256": "2" * 64,
                "source_group": "tier18_polls",
                "stored_bytes": len(geo_payload),
                "route": "geojson",
                "license_class": "public_domain_county",
                "quarantine_reason": "",
            }
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=True,
        keep_local=True,
        extra_quarantine={},
    )
    assert geo_rep["processed_files"] == 1
    assert geo_rep["invalid_coord_rows"] == 0

    # 3. Tabular family: strips 'Total' subtotal row AND quarantines hidden PII file!
    tab_rep = run_tabular_cluster_family(
        [
            {
                "r2_key": "raw/id/results.csv",
                "sha256": "3" * 64,
                "source_group": "tier1_id",
                "header_sig": "sig_good",
                "delimiter": ",",
                "header_row_index": 0,
                "stored_bytes": len(good_csv),
                "route": "tabular",
                "license_class": "public_domain_state",
                "quarantine_reason": "",
            },
            {
                "r2_key": "raw/fl/leaked_voters.csv",
                "sha256": "4" * 64,
                "source_group": "tier1_fl",
                "header_sig": "sig_bad",
                "delimiter": ",",
                "header_row_index": 0,
                "stored_bytes": len(pii_csv),
                "route": "tabular",
                "license_class": "public_domain_county",
                "quarantine_reason": "",
            },
        ],
        family="tabular",
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=True,
        keep_local=True,
        extra_quarantine={},
    )
    assert tab_rep["processed_files"] == 1
    assert tab_rep["subtotals_dropped"] == 1
    assert tab_rep["pii_quarantined_runtime_count"] == 1
    pq_good = tmp_path / "silver" / "v1" / "tabular" / "tier1_id__sig_good.parquet"
    assert len(pd.read_parquet(pq_good)) == 1

    # 4. CVR family: aggregates official Macomb JSONL and blocks KNOWN_MISLABELED_MIRROR_KEYS!
    cvr_rep = run_cvr_family(
        [
            {
                "r2_key": "raw/tier22c/macomb_event89.jsonl.gz",
                "sha256": "5" * 64,
                "source_group": "tier22c",
                "stored_bytes": len(macomb_jsonl),
                "route": "cvr_canonical",
                "vendor_hint": "macomb_ballot_verifier_jsonl",
                "detected_format": "json",
                "license_class": "public_domain_local",
                "source_trust": "official_or_primary",
                "quarantine_reason": "",
            },
            {
                "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz",
                "sha256": "6" * 64,
                "source_group": "votedatabase_cvr_mirror",
                "stored_bytes": 10,
                "route": "cvr_canonical",
                "vendor_hint": "dominion_csv_4row",
                "detected_format": "csv",
                "license_class": "open_academic_civic",
                "source_trust": "unverified_third_party_mirror",
                "quarantine_reason": "",
            },
        ],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=50 * 1024 * 1024,
        upload=True,
        keep_local=True,
        extra_quarantine={},
    )
    assert cvr_rep["processed_files"] == 1
    assert cvr_rep["skipped_files"] == 1
    assert cvr_rep["total_votes_aggregated"] == 1

    # 5. Phase 3 pre-pin blind audit gate passes on clean Silver outputs and catches planted leaks.
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory

    receipt = audit_silver_directory(tmp_path / "silver" / "v1", sample_size=10, seed=42)
    assert receipt["verdict"] == "PASS"
    assert receipt["p0_failure_count"] == 0
    assert receipt["parquets_audited"] >= 4

    # Planted negative control: leak a KNOWN_MISLABELED_MIRROR_KEYS file into Silver -> P0 FAIL!
    leaked_pq = tmp_path / "silver" / "v1" / "enr" / "planted_bad.parquet"
    pd.DataFrame(
        {
            "source_r2_key": ["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"],
            "votes": [5],
        }
    ).to_parquet(leaked_pq, index=False)
    bad_receipt = audit_silver_directory(tmp_path / "silver" / "v1", sample_size=10, seed=42)
    assert bad_receipt["verdict"] == "FAIL"
    assert any(
        f["gate"] == "mislabel_or_manual_quarantine_leak" for f in bad_receipt["p0_failures"]
    )

    # 6. Publisher refuses to publish when audit verdict == FAIL, and rebuilds clean indexes.
    from r2_silver_intake.cli.publish_silver_release import (
        publish_silver_release,
        rebuild_cluster_indexes,
    )

    bad_audit_path = tmp_path / "bad_audit.json"
    bad_audit_path.write_text(json.dumps(bad_receipt), encoding="utf-8")
    sc_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame({"r2_key": ["raw/a.csv"], "route": ["tabular"]}).to_parquet(sc_path, index=False)
    try:
        publish_silver_release(
            silver_v1_root=tmp_path / "silver" / "v1",
            schema_catalog_path=sc_path,
            audit_receipt_path=bad_audit_path,
            out_catalog_path=tmp_path / "silver_catalog.v1.json",
            client=client,  # type: ignore[arg-type]
            dry_run=True,
        )
        raise AssertionError("Expected ValueError on FAIL audit receipt")
    except ValueError as exc:
        assert "Refusing to publish" in str(exc)

    leaked_pq.unlink()
    rebuilt = rebuild_cluster_indexes(tmp_path / "silver" / "v1")
    assert rebuilt["tabular"] == 1

    # P0-6 negative control: publisher refuses schema_catalog.parquet containing a private path.
    good_audit_path = tmp_path / "good_audit.json"
    good_audit = audit_silver_directory(tmp_path / "silver" / "v1", sample_size=10, seed=42)
    assert good_audit["verdict"] == "PASS"
    good_audit_path.write_text(json.dumps(good_audit), encoding="utf-8")
    bad_sc = tmp_path / "bad_schema_catalog.parquet"
    pd.DataFrame(
        {
            "r2_key": ["raw/status.json"],
            "route": ["json_enr"],
            "sample_preview": ["/" + "Users" + "/alice/Work/secret"],
        }
    ).to_parquet(bad_sc, index=False)
    try:
        publish_silver_release(
            silver_v1_root=tmp_path / "silver" / "v1",
            schema_catalog_path=bad_sc,
            audit_receipt_path=good_audit_path,
            out_catalog_path=tmp_path / "silver_catalog.v1.json",
            client=client,  # type: ignore[arg-type]
            dry_run=True,
        )
        raise AssertionError("Expected ValueError on schema_catalog private leak")
    except ValueError as exc:
        assert "private leaks" in str(exc)


def test_shard_oversized_parquets_preserves_rows_schema_and_enclave_receipts(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.cli.publish_silver_release import shard_oversized_parquets

    fam_dir = tmp_path / "tabular"
    fam_dir.mkdir(parents=True)
    big_pq = fam_dir / "big_table.parquet"
    df = pd.DataFrame(
        {
            "row_id": list(range(5000)),
            "payload": [f"county_{i}_payload_{'x' * 60}_{i * 7}" for i in range(5000)],
        }
    )
    df.to_parquet(big_pq, index=False, compression="zstd")
    orig_size = big_pq.stat().st_size
    assert orig_size > 20_000

    rec_path = Path(str(big_pq) + ".sha256.json")
    rec_path.write_text(
        json.dumps(
            {
                "artifact": big_pq.name,
                "enclave_classification": "private_enclave_do_not_publish_public",
                "raw_sha256": {"raw/test/a.csv": "a" * 64},
                "silver_r2_key": f"silver_private/v1/tabular/{big_pq.name}",
                "extra_meta": {"enclave_classification": "private_enclave_do_not_publish_public"},
            }
        ),
        encoding="utf-8",
    )

    rep = shard_oversized_parquets(
        tmp_path,
        max_bytes=orig_size // 2,
        target_bytes=orig_size // 3,
    )
    assert rep["sharded_source_count"] == 1
    assert rep["total_shards_written"] >= 2
    assert not big_pq.exists()
    assert not rec_path.exists()

    shard_paths = sorted(fam_dir.glob("big_table__part*.parquet"))
    assert len(shard_paths) == rep["total_shards_written"]
    reconstructed = pd.concat([pd.read_parquet(p) for p in shard_paths], ignore_index=True)
    assert len(reconstructed) == len(df)
    assert reconstructed["row_id"].tolist() == df["row_id"].tolist()
    for idx, sp in enumerate(shard_paths):
        assert sp.stat().st_size <= orig_size // 2
        srec = json.loads(Path(str(sp) + ".sha256.json").read_text(encoding="utf-8"))
        assert srec["enclave_classification"] == "private_enclave_do_not_publish_public"
        assert srec["raw_sha256"] == {"raw/test/a.csv": "a" * 64}
        assert srec["parquet_sha256"] == srec["sha256"]
        assert srec["size_bytes"] == sp.stat().st_size
        assert srec["extra_meta"]["shard_index"] == idx
        assert srec["extra_meta"]["shard_count"] == len(shard_paths)
        assert srec["silver_r2_key"].endswith(sp.name)


def test_infer_state_abbr_prioritizes_directory_segment_over_multi_state_tier_name(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.cli.normalize_r2_silver import _infer_state_abbr
    from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_ARROW_SCHEMA

    assert (
        _infer_state_abbr(
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/ny/cvr_rcv_mirror/"
            "rcv_report_NY_nyc_2021_06.tar.xz"
        )
        == "NY"
    )
    assert (
        _infer_state_abbr(
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/ca/cvr_rcv_mirror/"
            "rcv_report_CA_sfo_2024_11.tar.xz"
        )
        == "CA"
    )
    assert (
        _infer_state_abbr(
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/in/cvr_official/hamilton_2024.zip"
        )
        == "IN"
    )
    assert (
        _infer_state_abbr(
            "raw/fetched-tier-bc/tier22b_cvr_ny_fl_az_mo/mo/st_louis_city/"
            "2025_municipal_cvr_CVRExport-8-27-2025.zip"
        )
        == "MO"
    )
    assert (
        _infer_state_abbr("raw/fetched-tier-bc/tier22b_cvr_ny_fl_az_mo/untagged_bundle.zip") == ""
    )
    assert _infer_state_abbr("raw/fetched-tier-bc/tier1_nc/enrs/2024_11_05/results.txt") == "NC"

    # Gate 4e catches cross-state CVR misattribution as a P0 failure.
    import pyarrow as pa
    import pyarrow.parquet as pq

    cvr_dir = tmp_path / "cvr_canonical"
    cvr_dir.mkdir(parents=True)
    bad_df = pd.DataFrame(
        [
            {
                "vendor_format": "preflib_rcv",
                "source_r2_key": (
                    "raw/fetched-tier-bc/tier21c_cvr_in_counties/ny/cvr_rcv_mirror/"
                    "rcv_report_NY_nyc_2021_06.tar.xz"
                ),
                "source_sha256": "a" * 64,
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "IN",
                "election_label": "2021",
                "precinct_name": "AD01",
                "ballot_type": "All",
                "contest_name": "Mayor",
                "selection_name": "Candidate A",
                "party": "",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 100,
            }
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(bad_df, schema=CVR_CANONICAL_ARROW_SCHEMA, preserve_index=False),
        cvr_dir / "bad_state.parquet",
    )
    receipt = audit_silver_directory(tmp_path, sample_size=5, seed=42)
    assert receipt["verdict"] == "FAIL"
    assert any(f["gate"] == "cvr_cross_state_misattribution" for f in receipt["p0_failures"])


class _StatefulFakeR2Client:
    """In-memory R2 REST v4 client tracking operation order, ETags, and deletes."""

    def __init__(self, initial: dict[str, bytes] | None = None, bucket: str = "dad-spicygov-raw"):
        self.bucket = bucket
        self.account_id = "174055408ff1560e60601c4d12c561c4"
        self.objects: dict[str, bytes] = dict(initial or {})
        self.ops: list[tuple[str, str]] = []
        self.on_list_manifests: Any = None
        self._manifest_list_count = 0

    def _info(self, key: str, data: bytes) -> Any:
        import hashlib

        from r2_silver_intake.cli import R2ObjectInfo

        return R2ObjectInfo(
            key=key,
            size=len(data),
            etag=hashlib.md5(data).hexdigest(),
        )

    def list_objects(self, prefix: str | None = None) -> list[Any]:
        if prefix == "manifests/":
            self._manifest_list_count += 1
            if self.on_list_manifests is not None:
                self.on_list_manifests(self._manifest_list_count, self)
        self.ops.append(("list", prefix or ""))
        return [
            self._info(k, v)
            for k, v in sorted(self.objects.items())
            if prefix is None or k.startswith(prefix)
        ]

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        import hashlib

        raw = src_path.read_bytes()
        self.objects[key] = raw
        self.ops.append(("put_file", key))
        return hashlib.sha256(raw).hexdigest(), hashlib.md5(raw).hexdigest(), len(raw)

    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None:
        self.objects[key] = data
        self.ops.append(("put_bytes", key))

    def put_json(self, key: str, payload: Any) -> bytes:
        from r2_silver_intake.cli import assert_no_private_leaks

        assert_no_private_leaks(payload, label=key)
        raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.objects[key] = raw
        self.ops.append(("put_json", key))
        return raw

    def stream_verify_object(
        self,
        key: str,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
        capture_max_bytes: int = 0,
    ) -> Any:
        import hashlib

        from r2_silver_intake.cli import StreamVerificationResult, verify_etag_and_size

        raw = self.objects[key]
        sha = hashlib.sha256(raw).hexdigest()
        md5 = hashlib.md5(raw).hexdigest()
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=len(raw),
            expected_etag=expected_etag,
            actual_md5=md5,
        )
        return StreamVerificationResult(
            key=key,
            size=len(raw),
            sha256=sha,
            md5=md5,
            etag=md5,
            body=raw if capture_max_bytes > 0 and len(raw) <= capture_max_bytes else None,
        )

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> Any:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.objects[key])
        return self.stream_verify_object(
            key, expected_size=expected_size, expected_etag=expected_etag
        )

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.ops.append(("delete", key))


def _write_clean_schema_catalog(path: Path) -> Path:
    pd.DataFrame(
        {
            "r2_key": ["raw/id/results.csv"],
            "route": ["tabular"],
            "license_class": ["public_domain_state"],
            "declared_ext": [".csv"],
            "detected_format": ["csv"],
        }
    ).to_parquet(path, index=False)
    return path


def _write_tabular_with_receipt(
    root: Path,
    rel_name: str,
    df: pd.DataFrame,
    *,
    prefix: str = "silver/v1",
    enclave: bool = False,
) -> tuple[Path, Path]:
    import hashlib

    pq_path = root / "tabular" / rel_name
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(pq_path, index=False, compression="zstd")
    raw = pq_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    md5 = hashlib.md5(raw).hexdigest()
    rec: dict[str, Any] = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "private" if enclave else "public",
        "adapter_id": "private_tabular" if enclave else "tabular",
        "parser_version": "private_tabular@2.0.0" if enclave else "tabular@2.0.0",
        "artifact": pq_path.name,
        "bytes": len(raw),
        "size_bytes": len(raw),
        "sha256": sha,
        "parquet_sha256": sha,
        "md5": md5,
        "rows": len(df),
        "source_urls": ["r2://dad-spicygov-raw/raw/id/results.csv"],
        "raw_sha256": {"raw/id/results.csv": "1" * 64},
        "silver_r2_key": f"{prefix}/tabular/{pq_path.name}",
        "extra_meta": {"source_group": pq_path.stem.split("__", 1)[0], "header_sig": "sig1"},
    }
    if enclave:
        rec["enclave_classification"] = "private_enclave_do_not_publish_public"
        rec["silver_prefix"] = "silver_private/v1"
        rec["extra_meta"]["enclave_classification"] = "private_enclave_do_not_publish_public"
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pq_path, rec_path


def test_publish_s3_cas_credential_scoping_and_mode_a_commit(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import hashlib

    import pytest

    from r2_silver_intake.cli.publish_silver_release import (
        _try_build_verified_s3_cas_adapter,
        publish_silver_release,
    )

    for var in (
        "DAD_RAW_R2_ACCESS_KEY_ID",
        "DAD_RAW_R2_SECRET_ACCESS_KEY",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "R2_BUCKET_NAME",
        "REFSPEC_R2_ACCESS_KEY_ID",
        "REFSPEC_R2_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(var, raising=False)

    # REFSPEC_R2_* must never be used.
    monkeypatch.setenv("REFSPEC_R2_ACCESS_KEY_ID", "refspec-key")
    monkeypatch.setenv("REFSPEC_R2_SECRET_ACCESS_KEY", "refspec-secret")
    assert (
        _try_build_verified_s3_cas_adapter(
            bucket="dad-spicygov-raw",
            account_id="acct",
            catalog_key="manifests/silver_catalog.v1.json",
        )
        is None
    )

    # R2_* for a different bucket (e.g. spicy-regs) must never be used.
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "other-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "other-secret")
    monkeypatch.setenv("R2_BUCKET_NAME", "spicy-regs")
    assert (
        _try_build_verified_s3_cas_adapter(
            bucket="dad-spicygov-raw",
            account_id="acct",
            catalog_key="manifests/silver_catalog.v1.json",
        )
        is None
    )

    # Mock R2S3StorageAdapter for Mode A CAS + conflict + 403 fallback.
    class _FakeErr(Exception):
        def __init__(self, code: str, msg: str = "") -> None:
            super().__init__(msg or code)
            self.code = code

    s3_calls: list[dict[str, Any]] = []
    s3_mode = {"head": "missing", "put_conflict": False}

    def _fake_head_etag() -> str:
        return '"Prior-ETag-AbC123"'

    class _FakeS3Adapter:
        def __init__(self, **kwargs: Any) -> None:
            self.bucket = kwargs["bucket"]

        def head_object(self, key: str) -> dict[str, Any]:
            if s3_mode["head"] == "missing":
                raise _FakeErr("CATALOG-OBJECT-MISSING", "not found")
            if s3_mode["head"] == "denied":
                raise _FakeErr("CATALOG-STORAGE-IO", "403 AccessDenied")
            return {"key": key, "etag": _fake_head_etag()}

        def put_bytes(
            self,
            key: str,
            data: bytes,
            *,
            content_type: str = "",
            if_match: str | None = None,
            if_none_match: bool = False,
        ) -> dict[str, Any]:
            s3_calls.append(
                {
                    "key": key,
                    "if_match": if_match,
                    "if_none_match": if_none_match,
                    "bytes": len(data),
                }
            )
            if key == "manifests/silver_catalog.v1.json" and s3_mode["put_conflict"]:
                raise _FakeErr("CATALOG-REMOTE-CONFLICT", "412 PreconditionFailed")
            client.objects[key] = data
            return {"key": key, "etag": hashlib.md5(data).hexdigest()}

    import ddk.platform

    monkeypatch.setattr(ddk.platform, "R2S3StorageAdapter", _FakeS3Adapter)
    monkeypatch.setenv("DAD_RAW_R2_ACCESS_KEY_ID", "dad-key")
    monkeypatch.setenv("DAD_RAW_R2_SECRET_ACCESS_KEY", "dad-secret")

    # 403/denied falls back cleanly unless require_s3_cas=True.
    s3_mode["head"] = "denied"
    assert (
        _try_build_verified_s3_cas_adapter(
            bucket="dad-spicygov-raw",
            account_id="acct",
            catalog_key="manifests/silver_catalog.v1.json",
        )
        is None
    )
    with pytest.raises(RuntimeError, match="S3 CAS verification HEAD failed"):
        _try_build_verified_s3_cas_adapter(
            bucket="dad-spicygov-raw",
            account_id="acct",
            catalog_key="manifests/silver_catalog.v1.json",
            require_s3_cas=True,
        )

    # First-write CATALOG-OBJECT-MISSING succeeds in Mode A (`if_none_match=True`).
    s3_mode["head"] = "missing"
    stage = tmp_path / "stage_s3"
    _write_tabular_with_receipt(
        stage, "grp__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["10"]})
    )
    sc_path = _write_clean_schema_catalog(tmp_path / "sc.parquet")
    client = _StatefulFakeR2Client()

    res = publish_silver_release(
        silver_v1_root=stage,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat.json",
        client=client,  # type: ignore[arg-type]
    )
    assert res["commit_mode"] == "s3_cas"
    assert res["prior_snapshot_r2_key"] is None
    assert res["snapshot_r2_key"].startswith("manifests/snapshots/silver_catalog.v1.")
    assert len(s3_calls) == 2
    assert s3_calls[0]["key"] == res["snapshot_r2_key"]
    assert s3_calls[0]["if_none_match"] is True
    assert s3_calls[1]["key"] == "manifests/silver_catalog.v1.json"
    assert s3_calls[1]["if_none_match"] is True

    # Mode A overwrite passes exact raw quoted S3 ETag (preserving quotes & case)
    # and archives prior live catalog under manifests/snapshots/ BEFORE overwriting live pointer.
    prior_live_bytes = client.objects["manifests/silver_catalog.v1.json"]
    s3_mode["head"] = "present"
    s3_mode["put_conflict"] = False
    s3_calls.clear()
    stage_v2 = tmp_path / "stage_s3_v2"
    _write_tabular_with_receipt(
        stage_v2, "grp__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["11"]})
    )
    res_v2 = publish_silver_release(
        silver_v1_root=stage_v2,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat_v2.json",
        client=client,  # type: ignore[arg-type]
    )
    assert res_v2["commit_mode"] == "s3_cas"
    assert res_v2["prior_snapshot_r2_key"] is not None
    assert res_v2["prior_snapshot_r2_key"].startswith(
        "manifests/snapshots/silver_catalog.v1.prior."
    )
    assert client.objects[res_v2["prior_snapshot_r2_key"]] == prior_live_bytes
    assert [c["key"] for c in s3_calls] == [
        res_v2["prior_snapshot_r2_key"],
        res_v2["snapshot_r2_key"],
        "manifests/silver_catalog.v1.json",
    ]
    assert s3_calls[0]["if_none_match"] is True
    assert s3_calls[1]["if_none_match"] is True
    assert s3_calls[2]["if_match"] == '"Prior-ETag-AbC123"'

    # Conditional PUT conflict (HTTP 412) aborts cleanly without overwriting.
    s3_mode["head"] = "present"
    s3_mode["put_conflict"] = True
    pre_conflict_bytes = client.objects["manifests/silver_catalog.v1.json"]
    with pytest.raises(RuntimeError, match="S3 CAS conflict"):
        publish_silver_release(
            silver_v1_root=stage,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "cat.json",
            client=client,  # type: ignore[arg-type]
        )
    assert client.objects["manifests/silver_catalog.v1.json"] == pre_conflict_bytes


def test_publish_rest_v4_concurrent_etag_abort_merge_live_and_post_commit_prune(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import pytest

    from r2_silver_intake.cli.publish_silver_release import (
        publish_silver_release,
        shard_oversized_parquets,
    )

    # Ensure REST v4 fallback (no S3 creds).
    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID"):
        monkeypatch.delenv(var, raising=False)

    sc_path = _write_clean_schema_catalog(tmp_path / "sc.parquet")

    # Release 1: publish untouched ENR-like-free tabular cluster + old unsharded table.
    stage1 = tmp_path / "stage1"
    _write_tabular_with_receipt(
        stage1,
        "keep_grp__sig1.parquet",
        pd.DataFrame({"county": ["Ada"], "votes": ["10"]}),
    )
    _write_tabular_with_receipt(
        stage1,
        "big_grp__sig1.parquet",
        pd.DataFrame(
            {"county": [f"C{i}" for i in range(40)], "votes": [str(i) for i in range(40)]}
        ),
    )
    _write_tabular_with_receipt(
        stage1,
        "explicit_old__sig1.parquet",
        pd.DataFrame({"county": ["Old"], "votes": ["1"]}),
    )
    client = _StatefulFakeR2Client()
    res1 = publish_silver_release(
        silver_v1_root=stage1,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat1.json",
        client=client,  # type: ignore[arg-type]
    )
    assert res1["commit_mode"] == "rest_v4_snapshot_etag_guard"
    assert res1["rebuilt_indexes"]["tabular"] == 3
    assert "silver/v1/tabular/_tabular_cluster_index.parquet" in client.objects
    assert res1["snapshot_r2_key"] in client.objects

    # Verify concurrent ETag mismatch aborts live catalog write cleanly.
    stage_race = tmp_path / "stage_race"
    _write_tabular_with_receipt(
        stage_race,
        "race_grp__sig1.parquet",
        pd.DataFrame({"county": ["Boise"], "votes": ["5"]}),
    )
    orig_cat_bytes = client.objects["manifests/silver_catalog.v1.json"]
    client._manifest_list_count = 0

    def _inject_race(count: int, c: _StatefulFakeR2Client) -> None:
        if count == 2:
            c.objects["manifests/silver_catalog.v1.json"] = b'{"concurrent": true}\n'

    client.on_list_manifests = _inject_race
    with pytest.raises(RuntimeError, match="Concurrent modification detected"):
        publish_silver_release(
            silver_v1_root=stage_race,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "cat_race.json",
            client=client,  # type: ignore[arg-type]
            merge_live=True,
        )
    client.on_list_manifests = None
    client.objects["manifests/silver_catalog.v1.json"] = orig_cat_bytes
    client.objects.pop("silver/v1/tabular/race_grp__sig1.parquet", None)
    client.objects.pop("silver/v1/tabular/race_grp__sig1.parquet.sha256.json", None)

    # Release 2: partial update with sharded big_grp + --merge-live + --prune-orphans + prune file.
    stage2 = tmp_path / "stage2"
    big_df = pd.DataFrame(
        {"county": [f"C{i}" for i in range(500)], "votes": [str(i) for i in range(500)]}
    )
    big_pq, _ = _write_tabular_with_receipt(stage2, "big_grp__sig1.parquet", big_df)
    shard_oversized_parquets(
        stage2,
        max_bytes=max(1, big_pq.stat().st_size // 2),
        target_bytes=max(1, big_pq.stat().st_size // 3),
    )
    assert list((stage2 / "tabular").glob("big_grp__sig1__part*.parquet"))

    prune_file = tmp_path / "prune.txt"
    prune_file.write_text(
        "# explicit orphan prune\nsilver/v1/tabular/explicit_old__sig1.parquet\n",
        encoding="utf-8",
    )
    client.ops.clear()
    res2 = publish_silver_release(
        silver_v1_root=stage2,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat2.json",
        client=client,  # type: ignore[arg-type]
        merge_live=True,
        prune_orphans=True,
        prune_keys_file=prune_file,
    )
    assert res2["commit_mode"] == "rest_v4_snapshot_etag_guard"
    assert res2["merged_index_families"] == ["tabular"]
    assert "silver/v1/tabular/keep_grp__sig1.parquet" in client.objects
    assert "silver/v1/tabular/big_grp__sig1.parquet" not in client.objects
    assert "silver/v1/tabular/explicit_old__sig1.parquet" not in client.objects
    assert "silver/v1/tabular/big_grp__sig1.parquet" in res2["pruned_orphan_keys"]
    assert "silver/v1/tabular/explicit_old__sig1.parquet" in res2["pruned_orphan_keys"]

    # Post-commit ordering: deletes must happen strictly after snapshot & live catalog put_json.
    snap_idx = next(
        i
        for i, (op, k) in enumerate(client.ops)
        if op == "put_json" and k == res2["snapshot_r2_key"]
    )
    live_idx = next(
        i
        for i, (op, k) in enumerate(client.ops)
        if op == "put_json" and k == "manifests/silver_catalog.v1.json"
    )
    del_indices = [i for i, (op, _k) in enumerate(client.ops) if op == "delete"]
    assert snap_idx < live_idx
    assert del_indices and min(del_indices) > live_idx

    # Untouched cluster row preserved in merged _tabular_cluster_index.parquet!
    merged_idx_path = tmp_path / "merged_idx.parquet"
    merged_idx_path.write_bytes(client.objects["silver/v1/tabular/_tabular_cluster_index.parquet"])
    idx_df = pd.read_parquet(merged_idx_path)
    idx_keys = set(idx_df["silver_r2_key"].astype(str))
    assert "silver/v1/tabular/keep_grp__sig1.parquet" in idx_keys
    assert "silver/v1/tabular/big_grp__sig1.parquet" not in idx_keys
    assert "silver/v1/tabular/explicit_old__sig1.parquet" not in idx_keys
    assert any("big_grp__sig1__part" in k for k in idx_keys)

    # Prune keys outside silver/v1/ must be rejected.
    bad_prune = tmp_path / "bad_prune.txt"
    bad_prune.write_text("manifests/silver_catalog.v1.json\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside allowed prefix"):
        publish_silver_release(
            silver_v1_root=stage2,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "cat3.json",
            client=client,  # type: ignore[arg-type]
            prune_keys_file=bad_prune,
            dry_run=True,
        )


def test_publish_inline_odcs_gate_and_private_enclave_guards(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import pytest

    from r2_silver_intake.cli.publish_silver_release import (
        publish_silver_private_enclave,
        publish_silver_release,
    )

    stage = tmp_path / "stage_odcs"
    enr_dir = stage / "enr"
    enr_dir.mkdir(parents=True)
    pd.DataFrame({"county": ["Ada"], "votes": [10]}).to_parquet(
        enr_dir / "election_results_canonical.parquet", index=False
    )
    sc_path = _write_clean_schema_catalog(tmp_path / "sc.parquet")
    client = _StatefulFakeR2Client()

    monkeypatch.setattr(
        "r2_silver_intake.cli.publish_silver_release.run_silver_odcs_quality_gate",
        lambda *_a, **_kw: {
            "verdict": "FAIL",
            "engine": "duckdb",
            "targets_checked": 1,
            "passed_rule_count": 3,
            "failed_rule_count": 1,
            "failures": [{"check_id": "silver_enr:bad"}],
            "ddk_conformance": {"decision": "passed"},
        },
    )
    with pytest.raises(ValueError, match="Silver ODCS quality gate FAIL"):
        publish_silver_release(
            silver_v1_root=stage,
            schema_catalog_path=sc_path,
            out_catalog_path=tmp_path / "cat.json",
            client=client,  # type: ignore[arg-type]
            dry_run=True,
        )

    monkeypatch.setattr(
        "r2_silver_intake.cli.publish_silver_release.run_silver_odcs_quality_gate",
        lambda *_a, **_kw: {
            "verdict": "PASS",
            "engine": "duckdb",
            "targets_checked": 1,
            "passed_rule_count": 4,
            "failed_rule_count": 0,
            "failures": [],
            "ddk_conformance": {"decision": "passed"},
        },
    )
    ok_res = publish_silver_release(
        silver_v1_root=stage,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat_ok.json",
        client=client,  # type: ignore[arg-type]
        dry_run=True,
    )
    assert ok_res["odcs_gate"]["verdict"] == "PASS"
    assert ok_res["odcs_gate"]["passed_rule_count"] == 4

    # Private enclave rejects receipt missing enclave_classification or leaking silver/v1/.
    priv_bad = tmp_path / "priv_bad"
    _write_tabular_with_receipt(
        priv_bad,
        "voter_roll__sig1.parquet",
        pd.DataFrame({"county": ["Ada"], "count": ["3"]}),
        prefix="silver/v1",
        enclave=True,
    )
    with pytest.raises(ValueError, match="public_prefix_leak_in_private"):
        publish_silver_private_enclave(
            silver_private_v1_root=priv_bad,
            out_catalog_path=tmp_path / "priv_cat.json",
            client=client,  # type: ignore[arg-type]
            dry_run=True,
        )

    priv_ok = tmp_path / "priv_ok"
    _write_tabular_with_receipt(
        priv_ok,
        "voter_roll__sig1.parquet",
        pd.DataFrame({"county": ["Ada"], "count": ["3"]}),
        prefix="silver_private/v1",
        enclave=True,
    )
    priv_res = publish_silver_private_enclave(
        silver_private_v1_root=priv_ok,
        out_catalog_path=tmp_path / "priv_ok_cat.json",
        client=client,  # type: ignore[arg-type]
    )
    assert priv_res["commit_mode"] == "rest_v4_snapshot_etag_guard"
    assert priv_res["prior_snapshot_r2_key"] is None
    assert priv_res["snapshot_r2_key"].startswith("manifests/snapshots/silver_private_catalog.v1.")
    assert "manifests/silver_private_catalog.v1.json" in client.objects


def test_publish_main_separate_private_prune_keys_and_enclave_merge_prune(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from r2_silver_intake.cli.publish_silver_release import main, publish_silver_private_enclave

    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID", "R2_BUCKET_NAME"):
        monkeypatch.delenv(var, raising=False)

    sc_path = _write_clean_schema_catalog(tmp_path / "sc.parquet")
    client = _StatefulFakeR2Client()

    # Seed public & private releases.
    pub_stage1 = tmp_path / "pub1"
    _write_tabular_with_receipt(
        pub_stage1, "pub_keep__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["1"]})
    )
    _write_tabular_with_receipt(
        pub_stage1, "pub_drop__sig1.parquet", pd.DataFrame({"county": ["Canyon"], "votes": ["2"]})
    )
    priv_stage1 = tmp_path / "priv1"
    _write_tabular_with_receipt(
        priv_stage1,
        "priv_keep__sig1.parquet",
        pd.DataFrame({"county": ["Ada"], "count": ["3"]}),
        prefix="silver_private/v1",
        enclave=True,
    )
    _write_tabular_with_receipt(
        priv_stage1,
        "priv_drop__sig1.parquet",
        pd.DataFrame({"county": ["Boise"], "count": ["4"]}),
        prefix="silver_private/v1",
        enclave=True,
    )

    monkeypatch.setattr(
        "r2_silver_intake.cli.publish_silver_release.load_r2_token", lambda **_: "t"
    )
    monkeypatch.setattr("r2_silver_intake.cli.publish_silver_release.R2Client", lambda **_: client)

    rc = main(
        [
            "--silver-root",
            str(pub_stage1),
            "--schema-catalog",
            str(sc_path),
            "--out-catalog",
            str(tmp_path / "pub_cat1.json"),
            "--silver-private-root",
            str(priv_stage1),
            "--out-private-catalog",
            str(tmp_path / "priv_cat1.json"),
        ]
    )
    assert rc == 0
    assert "silver/v1/tabular/pub_drop__sig1.parquet" in client.objects
    assert "silver_private/v1/tabular/priv_drop__sig1.parquet" in client.objects

    # Run main() with BOTH --prune-keys-file and --private-prune-keys-file under --merge-live.
    pub_prune = tmp_path / "pub_prune.txt"
    pub_prune.write_text("silver/v1/tabular/pub_drop__sig1.parquet\n", encoding="utf-8")
    priv_prune = tmp_path / "priv_prune.txt"
    priv_prune.write_text("silver_private/v1/tabular/priv_drop__sig1.parquet\n", encoding="utf-8")
    pub_stage2 = tmp_path / "pub2"
    _write_tabular_with_receipt(
        pub_stage2, "pub_new__sig1.parquet", pd.DataFrame({"county": ["Kootenai"], "votes": ["5"]})
    )
    priv_stage2 = tmp_path / "priv2"
    _write_tabular_with_receipt(
        priv_stage2,
        "priv_new__sig1.parquet",
        pd.DataFrame({"county": ["Twin"], "count": ["6"]}),
        prefix="silver_private/v1",
        enclave=True,
    )
    prior_pub_cat = client.objects["manifests/silver_catalog.v1.json"]
    prior_priv_cat = client.objects["manifests/silver_private_catalog.v1.json"]

    rc2 = main(
        [
            "--silver-root",
            str(pub_stage2),
            "--schema-catalog",
            str(sc_path),
            "--out-catalog",
            str(tmp_path / "pub_cat2.json"),
            "--silver-private-root",
            str(priv_stage2),
            "--out-private-catalog",
            str(tmp_path / "priv_cat2.json"),
            "--merge-live",
            "--prune-orphans",
            "--prune-keys-file",
            str(pub_prune),
            "--private-prune-keys-file",
            str(priv_prune),
        ]
    )
    assert rc2 == 0
    assert "silver/v1/tabular/pub_keep__sig1.parquet" in client.objects
    assert "silver/v1/tabular/pub_new__sig1.parquet" in client.objects
    assert "silver/v1/tabular/pub_drop__sig1.parquet" not in client.objects
    assert "silver_private/v1/tabular/priv_keep__sig1.parquet" in client.objects
    assert "silver_private/v1/tabular/priv_new__sig1.parquet" in client.objects
    assert "silver_private/v1/tabular/priv_drop__sig1.parquet" not in client.objects

    # Verify prior catalog snapshots exist for both public and private overwrites.
    pub_prior_snaps = [
        k for k in client.objects if k.startswith("manifests/snapshots/silver_catalog.v1.prior.")
    ]
    priv_prior_snaps = [
        k
        for k in client.objects
        if k.startswith("manifests/snapshots/silver_private_catalog.v1.prior.")
    ]
    assert pub_prior_snaps and client.objects[pub_prior_snaps[0]] == prior_pub_cat
    assert priv_prior_snaps and client.objects[priv_prior_snaps[0]] == prior_priv_cat

    # Explicit private enclave test with merge_live, prune_orphans, and unsharded->sharded.
    priv_stage3 = tmp_path / "priv3"
    _write_tabular_with_receipt(
        priv_stage3,
        "priv_new__sig1__part000.parquet",
        pd.DataFrame({"county": ["Twin"], "count": ["3"]}),
        prefix="silver_private/v1",
        enclave=True,
    )
    priv_stage3_res = publish_silver_private_enclave(
        silver_private_v1_root=priv_stage3,
        out_catalog_path=tmp_path / "priv_cat3.json",
        client=client,  # type: ignore[arg-type]
        auto_shard=False,
        merge_live=True,
        prune_orphans=True,
    )
    assert priv_stage3_res["carried_forward_count"] == 1
    assert priv_stage3_res["prior_snapshot_r2_key"] is not None
    assert (
        "silver_private/v1/tabular/priv_new__sig1.parquet" in priv_stage3_res["pruned_orphan_keys"]
    )
    assert "silver_private/v1/tabular/priv_new__sig1.parquet" not in client.objects
    assert "silver_private/v1/tabular/priv_keep__sig1.parquet" in client.objects


def test_publish_shard_transitions_and_default_no_deletes(tmp_path: Path, monkeypatch: Any) -> None:
    from r2_silver_intake.cli.publish_silver_release import publish_silver_release

    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID", "R2_BUCKET_NAME"):
        monkeypatch.delenv(var, raising=False)

    sc_path = _write_clean_schema_catalog(tmp_path / "sc.parquet")
    client = _StatefulFakeR2Client()

    # 1. Seed unsharded `big_grp__sig1.parquet` + untouched `keep_grp__sig1.parquet`.
    s1 = tmp_path / "s1"
    _write_tabular_with_receipt(
        s1, "keep_grp__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["10"]})
    )
    _write_tabular_with_receipt(
        s1,
        "big_grp__sig1.parquet",
        pd.DataFrame({"county": ["A", "B", "C"], "votes": ["1", "2", "3"]}),
    )
    publish_silver_release(
        silver_v1_root=s1,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "c1.json",
        client=client,  # type: ignore[arg-type]
        auto_shard=False,
    )

    # 2. unsharded -> 3 shards with prune_orphans=False: ZERO deletes, catalog & index updated.
    s2 = tmp_path / "s2"
    for i in range(3):
        _write_tabular_with_receipt(
            s2,
            f"big_grp__sig1__part{i:03d}.parquet",
            pd.DataFrame({"county": [f"P{i}"], "votes": [str(i)]}),
        )
    client.ops.clear()
    r2 = publish_silver_release(
        silver_v1_root=s2,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "c2.json",
        client=client,  # type: ignore[arg-type]
        auto_shard=False,
        merge_live=True,
        prune_orphans=False,
    )
    assert r2["pruned_orphan_keys"] == []
    assert not any(op == "delete" for op, _ in client.ops)
    assert "silver/v1/tabular/big_grp__sig1.parquet" in client.objects
    cat2 = json.loads(client.objects["manifests/silver_catalog.v1.json"])
    cat2_keys = {a["silver_r2_key"] for a in cat2["families"]["tabular"]["artifacts"]}
    assert "silver/v1/tabular/big_grp__sig1.parquet" not in cat2_keys
    assert "silver/v1/tabular/keep_grp__sig1.parquet" in cat2_keys
    assert {f"silver/v1/tabular/big_grp__sig1__part{i:03d}.parquet" for i in range(3)} <= cat2_keys

    # 3. N=3 shards -> M=2 shards with prune_orphans=True: part002 pruned from R2, catalog & index.
    s3 = tmp_path / "s3"
    for i in range(2):
        _write_tabular_with_receipt(
            s3,
            f"big_grp__sig1__part{i:03d}.parquet",
            pd.DataFrame({"county": [f"Q{i}"], "votes": [str(i + 10)]}),
        )
    r3 = publish_silver_release(
        silver_v1_root=s3,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "c3.json",
        client=client,  # type: ignore[arg-type]
        auto_shard=False,
        merge_live=True,
        prune_orphans=True,
    )
    assert "silver/v1/tabular/big_grp__sig1__part002.parquet" in r3["pruned_orphan_keys"]
    assert "silver/v1/tabular/big_grp__sig1__part002.parquet" not in client.objects
    idx3_p = tmp_path / "idx3.parquet"
    idx3_p.write_bytes(client.objects["silver/v1/tabular/_tabular_cluster_index.parquet"])
    idx3_keys = set(pd.read_parquet(idx3_p)["silver_r2_key"].astype(str))
    assert "silver/v1/tabular/big_grp__sig1__part002.parquet" not in idx3_keys
    assert "silver/v1/tabular/big_grp__sig1__part000.parquet" in idx3_keys
    assert "silver/v1/tabular/big_grp__sig1__part001.parquet" in idx3_keys
    assert "silver/v1/tabular/keep_grp__sig1.parquet" in idx3_keys

    # 4. sharded (2 shards) -> unsharded with prune_orphans=True: part000 & part001 pruned.
    s4 = tmp_path / "s4"
    _write_tabular_with_receipt(
        s4,
        "big_grp__sig1.parquet",
        pd.DataFrame({"county": ["Final"], "votes": ["99"]}),
    )
    r4 = publish_silver_release(
        silver_v1_root=s4,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "c4.json",
        client=client,  # type: ignore[arg-type]
        auto_shard=False,
        merge_live=True,
        prune_orphans=True,
    )
    assert "silver/v1/tabular/big_grp__sig1__part000.parquet" in r4["pruned_orphan_keys"]
    assert "silver/v1/tabular/big_grp__sig1__part001.parquet" in r4["pruned_orphan_keys"]
    assert "silver/v1/tabular/big_grp__sig1__part000.parquet" not in client.objects
    assert "silver/v1/tabular/big_grp__sig1__part001.parquet" not in client.objects
    cat4 = json.loads(client.objects["manifests/silver_catalog.v1.json"])
    cat4_keys = {a["silver_r2_key"] for a in cat4["families"]["tabular"]["artifacts"]}
    assert "silver/v1/tabular/big_grp__sig1.parquet" in cat4_keys
    assert "silver/v1/tabular/keep_grp__sig1.parquet" in cat4_keys
    assert not any("big_grp__sig1__part" in k for k in cat4_keys)
    idx4_p = tmp_path / "idx4.parquet"
    idx4_p.write_bytes(client.objects["silver/v1/tabular/_tabular_cluster_index.parquet"])
    idx4_keys = set(pd.read_parquet(idx4_p)["silver_r2_key"].astype(str))
    assert "silver/v1/tabular/big_grp__sig1.parquet" in idx4_keys
    assert not any("big_grp__sig1__part" in k for k in idx4_keys)


def test_publish_p2_supporting_manifest_guard_env_isolation_and_audit_kwargs(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import pytest

    from r2_silver_intake.cli.publish_silver_release import (
        _call_audit_silver_directory,
        _try_build_verified_s3_cas_adapter,
        publish_silver_release,
        rebuild_cluster_indexes,
    )

    # 1. Supporting manifests are NOT overwritten when live catalog drifts concurrently.
    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID", "R2_BUCKET_NAME"):
        monkeypatch.delenv(var, raising=False)
    sc1 = _write_clean_schema_catalog(tmp_path / "sc1.parquet")
    inv1 = tmp_path / "inv1.json"
    inv1.write_text(json.dumps({"issues": []}), encoding="utf-8")
    stage = tmp_path / "stage_p2"
    _write_tabular_with_receipt(
        stage, "grp__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["1"]})
    )
    client = _StatefulFakeR2Client()
    publish_silver_release(
        silver_v1_root=stage,
        schema_catalog_path=sc1,
        invalid_audit_path=inv1,
        out_catalog_path=tmp_path / "c1.json",
        client=client,  # type: ignore[arg-type]
    )
    orig_sc = client.objects["manifests/schema_catalog.parquet"]
    orig_inv = client.objects["manifests/raw_invalid_data_audit.v1.json"]

    sc2 = tmp_path / "sc2.parquet"
    pd.DataFrame(
        {
            "r2_key": ["raw/id/results_v2.csv"],
            "route": ["tabular"],
            "license_class": ["public_domain_state"],
            "declared_ext": [".csv"],
            "detected_format": ["csv"],
        }
    ).to_parquet(sc2, index=False)
    inv2 = tmp_path / "inv2.json"
    inv2.write_text(json.dumps({"issues": ["new"]}), encoding="utf-8")
    client._manifest_list_count = 0

    def _drift(count: int, c: _StatefulFakeR2Client) -> None:
        if count == 2:
            c.objects["manifests/silver_catalog.v1.json"] = b'{"drifted": true}\n'

    client.on_list_manifests = _drift
    with pytest.raises(RuntimeError, match="Concurrent modification detected"):
        publish_silver_release(
            silver_v1_root=stage,
            schema_catalog_path=sc2,
            invalid_audit_path=inv2,
            out_catalog_path=tmp_path / "c2.json",
            client=client,  # type: ignore[arg-type]
        )
    assert client.objects["manifests/schema_catalog.parquet"] == orig_sc
    assert client.objects["manifests/raw_invalid_data_audit.v1.json"] == orig_inv

    # 2. _call_audit_silver_directory forwards visibility & require_receipts to **kwargs wrappers.
    seen_kw: dict[str, Any] = {}

    def _kwargs_audit(root: Path, **kw: Any) -> dict[str, Any]:
        seen_kw.update(kw)
        return {"verdict": "PASS", "p0_failure_count": 0}

    monkeypatch.setattr(
        "r2_silver_intake.cli.publish_silver_release.audit_silver_directory", _kwargs_audit
    )
    _call_audit_silver_directory(stage, visibility="private", require_receipts=True)
    assert seen_kw["visibility"] == "private"
    assert seen_kw["require_receipts"] is True

    # 3. _try_build_verified_s3_cas_adapter never mixes env_file and os.environ credentials.
    env_file = tmp_path / ".env"
    env_file.write_text("R2_BUCKET_NAME=dad-spicygov-raw\n", encoding="utf-8")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "ambient-key")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "ambient-secret")
    assert (
        _try_build_verified_s3_cas_adapter(
            bucket="dad-spicygov-raw",
            account_id="acct",
            catalog_key="manifests/silver_catalog.v1.json",
            env_file=env_file,
        )
        is None
    )

    # 4. rebuild_cluster_indexes threads custom bucket into parquet metadata source_urls.
    custom_stage = tmp_path / "custom_bucket"
    _write_tabular_with_receipt(
        custom_stage, "grp__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["1"]})
    )
    rebuild_cluster_indexes(custom_stage, bucket="custom-test-bucket")
    idx_rec = json.loads(
        (custom_stage / "tabular" / "_tabular_cluster_index.parquet.sha256.json").read_text(
            encoding="utf-8"
        )
    )
    assert idx_rec["source_urls"] == ["r2://custom-test-bucket/manifests/schema_catalog.parquet"]
