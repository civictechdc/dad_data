"""Check derived schemas, release publication and orphan handling."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ddk.odcs_sql_runner import compile_contract_quality_counters
from derived_fixtures import (
    _derived_row,
    _MockR2Client,
    _write_derived_with_receipt,
    _write_schema_catalog,
    _write_tabular_with_receipt,
)
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2ObjectInfo,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.publish_silver_release import (
    _compute_next_release_ordinal,
    _merge_live_catalog_entries,
    publish_silver_release,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
)
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    SILVER_FAMILIES,
    SILVER_FAMILY_TARGETS,
    load_silver_contracts,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def test_silver_derived_odcs_gate_conformance_and_4family_compat(tmp_path: Path) -> None:
    """Verify silver_derived.odcs.json conformance, defect rejection, and 4-family compat."""
    assert "derived" in SILVER_FAMILIES
    contracts = load_silver_contracts(CONTRACTS_DIR)
    assert "silver_derived.odcs.json" in contracts
    derived_target = next(t for t in SILVER_FAMILY_TARGETS if t.family == "derived")
    compiled = compile_contract_quality_counters(
        contracts[derived_target.contract_filename],
        table_name=derived_target.table_name,
        dialect="duckdb",
    )
    assert compiled["unmapped"] == []
    assert len(compiled["rules"]) >= 4

    # 1. Valid derived Parquet passes gate + DDK conformance.
    ok_root = tmp_path / "derived_ok" / "silver" / "v1"
    _write_derived_with_receipt(ok_root, "turnout.parquet", [_derived_row()])
    ok_gate = run_silver_odcs_quality_gate(ok_root, engine="duckdb-python", families=["derived"])
    assert ok_gate["verdict"] == "PASS", ok_gate["failures"]
    assert ok_gate["ddk_conformance"]["decision"] == "passed"
    assert ok_gate["families"]["derived"]["verdict"] == "PASS"

    # 2. Invalid derived Parquet fails k_min < 11, asserted=True, empty envelope, and U+FFFD.
    bad_root = tmp_path / "derived_bad" / "silver" / "v1"
    _write_derived_with_receipt(
        bad_root,
        "bad_derived.parquet",
        [
            _derived_row(k_min=5, asserted=True, geo_id="", state="G\ufffd"),
        ],
    )
    bad_gate = run_silver_odcs_quality_gate(bad_root, engine="duckdb-python", families=["derived"])
    assert bad_gate["verdict"] == "FAIL"
    failed_ids = {f["check_id"] for f in bad_gate["failures"]}
    assert {
        "derived-k-min-at-least-11",
        "derived-asserted-false",
        "derived-envelope-fields-non-empty",
        "derived-no-control-or-replacement-chars",
    } <= failed_ids

    # 3. Existing 4-family public tree WITHOUT derived/ passes cleanly (require_all_families=False).
    four_root = tmp_path / "four_fam" / "silver" / "v1"
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "vendor": "enhanced_voting",
                    "source_r2_key": "raw/ga/enr.json",
                    "source_sha256": "a" * 64,
                    "source_trust": "official_or_primary",
                    "election_name": "2024 General",
                    "election_date": "2024-11-05",
                    "state_abbr": "GA",
                    "jurisdiction_name": "Fulton",
                    "precinct_name": "",
                    "contest_id": "C1",
                    "contest_name": "President",
                    "contest_type": "Candidate",
                    "vote_for": 1,
                    "choice_id": "CH1",
                    "choice_name": "Alice",
                    "party": "DEM",
                    "vote_type": "Election Day",
                    "votes": 100,
                    "precincts_participating": 10,
                    "precincts_reported": 10,
                    "vendor_total_votes": 100,
                    "is_virtual_precinct": False,
                    "jurisdiction_level": "county",
                    "is_summary": False,
                }
            ]
        ),
        four_root / "enr" / "enr.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=["https://example.gov/enr.json"],
    )
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "vendor_format": "dominion_json",
                    "source_r2_key": "raw/co/cvr.json",
                    "source_sha256": "b" * 64,
                    "source_trust": "official_or_primary",
                    "reconciled_vs_official": True,
                    "jurisdiction_name": "Boulder",
                    "election_label": "2024 General",
                    "precinct_name": "P1",
                    "ballot_type": "Mail",
                    "contest_name": "President",
                    "selection_name": "Alice",
                    "party": "DEM",
                    "is_overvote": False,
                    "is_undervote": False,
                    "is_writein": False,
                    "votes": 50,
                }
            ]
        ),
        four_root / "cvr_canonical" / "cvr.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["https://example.gov/cvr.json"],
    )
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/nc/p.geojson",
                    "source_sha256": "c" * 64,
                    "feature_index": 0,
                    "feature_id": "f0",
                    "geometry_type": "Point",
                    "lon_min": -78.6,
                    "lat_min": 35.7,
                    "lon_max": -78.6,
                    "lat_max": 35.7,
                    "centroid_lon": -78.6,
                    "centroid_lat": 35.7,
                    "coords_valid": True,
                    "properties_json": '{"name":"P1"}',
                    "geometry_json": '{"type":"Point","coordinates":[-78.6,35.7]}',
                }
            ]
        ),
        four_root / "geojson" / "geo.parquet",
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=["https://example.gov/p.geojson"],
    )
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/co/a.pdf",
                    "source_sha256": "d" * 64,
                    "source_group": "audits",
                    "source_trust": "official_or_primary",
                    "doc_category": "audit",
                    "page_count": 2,
                    "extracted_pages": 2,
                    "mean_chars_per_page": 200.0,
                    "needs_ocr": False,
                    "pii_flagged": False,
                    "detected_years_json": '["2024"]',
                    "table_rows_extracted": 1,
                    "title_preview": "Audit",
                    "extractor_tool": "poppler",
                    "complete": True,
                    "truncated": False,
                    "pages_total": 2,
                    "pages_processed": 2,
                    "incomplete_pages": [],
                    "timed_out_pages": [],
                    "unreadable_pages": [],
                    "page_failure_status": "none",
                }
            ]
        ),
        four_root / "pdf_reports" / "pdf_summary.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/a.pdf"],
    )
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "source_r2_key": "raw/co/a.pdf",
                    "source_sha256": "d" * 64,
                    "source_group": "audits",
                    "source_trust": "official_or_primary",
                    "doc_category": "audit",
                    "page_num": 1,
                    "row_index": 1,
                    "label_col": "Adams",
                    "cells_json": '["Adams","10"]',
                    "numeric_values_json": "[10.0]",
                    "is_subtotal_row": False,
                }
            ]
        ),
        four_root / "pdf_reports" / "pdf_tables.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/a.pdf"],
    )
    four_gate = run_silver_odcs_quality_gate(
        four_root, engine="duckdb-python", require_all_families=False
    )
    assert four_gate["verdict"] == "PASS", four_gate["failures"]
    assert four_gate["families"]["derived"]["verdict"] == "SKIPPED"


def test_publish_derived_family_catalog_seals_merge_live_and_orphan_protection(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Publish separates derived_families, emits monotonic seals, carries forward & protects."""
    for var in ("DAD_RAW_R2_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID", "R2_BUCKET_NAME"):
        monkeypatch.delenv(var, raising=False)

    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/id/results.csv",
                "route": "tabular",
                "license_class": "public_domain_state",
                "declared_ext": ".csv",
                "detected_format": "csv",
            },
            {
                "r2_key": "raw/ga/eavs_2024.csv",
                "route": "tabular",
                "license_class": "public_domain_state",
                "declared_ext": ".csv",
                "detected_format": "csv",
            },
        ],
    )

    stage1 = tmp_path / "stage1"
    _write_tabular_with_receipt(
        stage1, "id_tab__sig1.parquet", pd.DataFrame({"county": ["Ada"], "votes": ["50"]})
    )
    der_pq, _ = _write_derived_with_receipt(
        stage1, "ga_mail_rejections.parquet", [_derived_row(), _derived_row(geo_id="13089")]
    )
    der_sha = hashlib.sha256(der_pq.read_bytes()).hexdigest()
    client = _MockR2Client()

    # 1. --dry-run returns seal_preview, separates derived_families, writes ZERO R2 objects.
    dry_cat_path = tmp_path / "dry_cat.json"
    dry_res = publish_silver_release(
        silver_v1_root=stage1,
        schema_catalog_path=sc_path,
        out_catalog_path=dry_cat_path,
        client=client,  # type: ignore[arg-type]
        dry_run=True,
    )
    assert dry_res["dry_run"] is True
    assert client.objects == {}
    assert "seal_preview" in dry_res
    sp = dry_res["seal_preview"]
    assert sp["schema_version"] == "eavs_silver_release_seal.v1"
    assert sp["release_ordinal"] == 1
    assert sp["catalog_r2_key"] == "manifests/silver_catalog.v1.json"
    assert sp["catalog_sha256"] == hashlib.sha256(dry_cat_path.read_bytes()).hexdigest()
    assert sp["derived_artifact_sha256s"] == {
        "silver/v1/derived/ga_mail_rejections.parquet": der_sha
    }
    assert sp["odcs_gate"]["verdict"] == "PASS"
    assert sp["pre_pin_blind_audit"]["verdict"] == "PASS"

    dry_cat = json.loads(dry_cat_path.read_text(encoding="utf-8"))
    assert "derived" not in dry_cat["families"]
    assert "derived" in dry_cat["derived_families"]
    assert dry_cat["summary"]["families"] == ["tabular"]
    assert dry_cat["summary"]["derived_families"] == ["derived"]
    assert dry_cat["summary"]["derived_silver_parquets"] == 1
    # tabular (1 data + 1 _tabular_cluster_index) + 1 derived = 3 parquets total.
    assert dry_cat["summary"]["total_silver_parquets"] == 3

    # 2. Live publish #1: uploads derived + receipt, verifies readback, emits seal 000001.
    res1 = publish_silver_release(
        silver_v1_root=stage1,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat1.json",
        client=client,  # type: ignore[arg-type]
    )
    assert res1["release_ordinal"] == 1
    assert res1["seal_r2_key"].startswith("manifests/seals/silver_release.000001.")
    assert res1["seal_r2_key"].endswith(".seal.json")
    assert res1["seal_r2_key"] in client.objects
    assert "silver/v1/derived/ga_mail_rejections.parquet" in client.objects
    assert "silver/v1/derived/ga_mail_rejections.parquet.sha256.json" in client.objects
    readback_fams = {r["family"] for r in res1["sampled_family_readbacks"]}
    assert {"tabular", "derived"} <= readback_fams

    seal1 = json.loads(client.objects[res1["seal_r2_key"]])
    cat1_bytes = client.objects["manifests/silver_catalog.v1.json"]
    assert seal1["schema_version"] == "eavs_silver_release_seal.v1"
    assert seal1["release_ordinal"] == 1
    assert seal1["catalog_sha256"] == hashlib.sha256(cat1_bytes).hexdigest()
    assert seal1["snapshot_r2_key"] == res1["snapshot_r2_key"]
    assert seal1["prior_snapshot_r2_key"] is None
    assert seal1["derived_artifact_sha256s"] == {
        "silver/v1/derived/ga_mail_rejections.parquet": der_sha
    }

    # 3. Live publish #2 (--merge-live + --prune-orphans) stages ONLY a new tabular file:
    #    live derived artifact must be carried forward, protected from pruning, and sealed 000002.
    stage2 = tmp_path / "stage2"
    _write_tabular_with_receipt(
        stage2, "id_tab2__sig1.parquet", pd.DataFrame({"county": ["Boise"], "votes": ["75"]})
    )
    res2 = publish_silver_release(
        silver_v1_root=stage2,
        schema_catalog_path=sc_path,
        out_catalog_path=tmp_path / "cat2.json",
        client=client,  # type: ignore[arg-type]
        merge_live=True,
        prune_orphans=True,
    )
    assert res2["release_ordinal"] == 2
    assert res2["seal_r2_key"].startswith("manifests/seals/silver_release.000002.")
    assert "silver/v1/derived/ga_mail_rejections.parquet" in client.objects
    assert "silver/v1/derived/ga_mail_rejections.parquet.sha256.json" in client.objects
    assert "silver/v1/derived/ga_mail_rejections.parquet" not in res2["pruned_orphan_keys"]

    cat2 = json.loads(client.objects["manifests/silver_catalog.v1.json"])
    assert "derived" not in cat2["families"]
    assert [a["silver_r2_key"] for a in cat2["derived_families"]["derived"]["artifacts"]] == [
        "silver/v1/derived/ga_mail_rejections.parquet"
    ]
    assert cat2["summary"]["derived_silver_parquets"] == 1
    assert cat2["summary"]["derived_families"] == ["derived"]
    assert "derived" in {r["family"] for r in res2["sampled_family_readbacks"]}

    seal2 = json.loads(client.objects[res2["seal_r2_key"]])
    assert seal2["release_ordinal"] == 2
    assert seal2["prior_snapshot_r2_key"] == res2["prior_snapshot_r2_key"]
    assert seal2["derived_artifact_sha256s"] == {
        "silver/v1/derived/ga_mail_rejections.parquet": der_sha
    }

    # 4. Monotonic ordinal respects prior_seal_ordinal / release_ordinal even if seals are absent.
    assert _compute_next_release_ordinal({}, {"prior_seal_ordinal": 7}) == 8
    assert _compute_next_release_ordinal({}, {"release_ordinal": 12}) == 13
    assert (
        _compute_next_release_ordinal(
            {"manifests/seals/silver_release.000015.20261225T000000Z.seal.json": object()},
            {"release_ordinal": 12},
        )
        == 16
    )


def test_polish_dict_encoded_string_leak_and_future_derived_family_merge(tmp_path: Path) -> None:
    """Polish: dict-encoded strings catch silver_private; merge preserves derived_families."""
    # 1. Dictionary-encoded string column containing "silver_private" triggers P0 leak.
    dict_root = tmp_path / "dict_leak" / "v1"
    dict_pq = dict_root / "derived" / "dict_leak.parquet"
    dict_pq.parent.mkdir(parents=True, exist_ok=True)
    dict_arr = pa.array(
        ["silver_private/v1/voter_panel.parquet"], type=pa.string()
    ).dictionary_encode()
    pq.write_table(
        pa.table(
            {
                "derived_table_id": dict_arr,
                "ballots_cast": pa.array([25], type=pa.int64()),
            }
        ),
        dict_pq,
    )
    raw = dict_pq.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    md5 = hashlib.md5(raw).hexdigest()
    Path(str(dict_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "derived_builder",
                "parser_version": "derived@1.0.0",
                "artifact": dict_pq.name,
                "silver_r2_key": f"silver/v1/derived/{dict_pq.name}",
                "bytes": len(raw),
                "size_bytes": len(raw),
                "sha256": sha,
                "parquet_sha256": sha,
                "md5": md5,
                "rows": 1,
                "row_count": 1,
                "asserted": False,
                "disclosure_control": {
                    "k_min": 11,
                    "rule_registry": "derived_rules@1.0.0",
                    "suppressed_record_share": 0.0,
                },
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/ga/eavs_2024.csv"],
                "raw_sha256": {"raw/ga/eavs_2024.csv": "1" * 64},
            }
        ),
        encoding="utf-8",
    )
    dict_audit = audit_silver_directory(dict_root, require_receipts=True, workers=1)
    assert dict_audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == "derived_provenance_path_leak" and f["data_silver_private"] is True
        for f in dict_audit["p0_failures"]
    )

    # 2. _merge_live_catalog_entries keeps a future second derived family under derived_families.
    art_key = "silver/v1/derived_ml/model_scores.parquet"
    art_md5 = "d41d8cd98f00b204e9800998ecf8427e"
    catalog: dict[str, Any] = {
        "families": {},
        "derived_families": {},
        "summary": {},
    }
    live_catalog: dict[str, Any] = {
        "families": {},
        "derived_families": {
            "derived_ml": {
                "parquet_count": 1,
                "row_count": 100,
                "parquet_bytes": 4096,
                "artifacts": [
                    {
                        "silver_r2_key": art_key,
                        "raw_r2_keys": ["raw/test/model_inputs.csv"],
                        "parquet_bytes": 4096,
                        "parquet_md5": art_md5,
                        "parquet_sha256": "f" * 64,
                        "row_count": 100,
                    }
                ],
            }
        },
    }
    carried = _merge_live_catalog_entries(
        catalog,
        live_catalog=live_catalog,
        existing_objects={art_key: R2ObjectInfo(key=art_key, size=4096, etag=art_md5)},
        staged_keys=set(),
        staged_base_keys=set(),
        explicit_prune_keys=set(),
    )
    assert carried == [art_key]
    assert "derived_ml" in catalog["derived_families"]
    assert "derived_ml" not in catalog["families"]
    assert catalog["summary"]["derived_families"] == ["derived_ml"]
    assert catalog["summary"]["derived_silver_parquets"] == 1


def test_delete_orphan_keys_concurrent_sorted_and_edge_cases() -> None:
    import threading

    from r2_silver_intake.cli.publish_silver_release import _delete_orphan_keys

    deleted: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=2.0)

    class _FakeClient:
        def delete_object(self, key: str) -> None:
            if key in {"k1", "k2"}:
                barrier.wait()
            with lock:
                deleted.append(key)

    fake = _FakeClient()
    assert _delete_orphan_keys(fake, [], workers=4, label="test") == []  # type: ignore[arg-type]

    res = _delete_orphan_keys(
        fake,  # type: ignore[arg-type]
        ["k3", "k1", "k2", "k0"],
        workers=4,
        label="test",
    )
    assert res == ["k0", "k1", "k2", "k3"]
    assert sorted(deleted) == ["k0", "k1", "k2", "k3"]

    deleted.clear()
    res_serial = _delete_orphan_keys(
        fake,  # type: ignore[arg-type]
        ["s2", "s1"],
        workers=1,
        label="test",
    )
    assert res_serial == ["s1", "s2"]
    assert deleted == ["s1", "s2"]


def test_delete_orphan_keys_propagates_worker_exception() -> None:
    import pytest

    from r2_silver_intake.cli.publish_silver_release import _delete_orphan_keys

    class _BoomClient:
        def delete_object(self, key: str) -> None:
            if key == "bad":
                raise RuntimeError("delete failed")

    with pytest.raises(RuntimeError, match="delete failed"):
        _delete_orphan_keys(_BoomClient(), ["ok1", "bad", "ok2"], workers=3, label="test")  # type: ignore[arg-type]
