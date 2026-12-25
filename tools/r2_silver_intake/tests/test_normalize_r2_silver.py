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
