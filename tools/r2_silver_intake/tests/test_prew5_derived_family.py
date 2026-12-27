"""PreW5-B tests for first-class ``derived`` family (Gate 6, ODCS, catalog/seals) & H1 hook."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ddk.odcs_sql_runner import compile_contract_quality_counters
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r2_silver_intake.cli import (
    DEFAULT_RAW_BUCKET,
    R2ObjectInfo,
    StreamVerificationResult,
    verify_etag_and_size,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.publish_silver_release import (
    _compute_next_release_ordinal,
    _merge_live_catalog_entries,
    publish_silver_release,
)
from r2_silver_intake.common import _emit_receipt_v2, stamp_parquet_receipt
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
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    SILVER_FAMILIES,
    SILVER_FAMILY_TARGETS,
    load_silver_contracts,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def _derived_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "derived_table_id": "mail_rejection_county_2024",
        "state": "GA",
        "geo_grain": "county",
        "geo_id": "13121",
        "k_min": 11,
        "asserted": False,
        "source_trust": "official_or_primary",
        "rule_registry_version": "derived_rules@1.0.0",
        "ballots_cast": 150,
        "voters_active": 400,
        "rejected_count": 12,
        "total_mailed": 180,
        "count": 25,
        "n": 11,
        "ballots_share": 0.08,
        "voters_rate": 0.45,
        "rejected_pct": 4.2,
        "turnout_ratio": 0.62,
        "processing_days": 3,
        "p25": 2,
        "p50": 5,
        "p75": 8,
        "p90": 9,
        "year": 2024,
        "election_year": 2024,
        "is_suppressed": 1,
        "quality_flag": 2,
    }
    row.update(overrides)
    return row


def _write_derived_with_receipt(
    root: Path,
    filename: str,
    rows: list[dict[str, Any]],
    *,
    receipt_overrides: dict[str, Any] | None = None,
    extra_meta: dict[str, Any] | None = None,
    source_r2_key: str = "raw/ga/eavs_2024.csv",
    row_group_size: int | None = None,
) -> tuple[Path, Path]:
    pq_path = root / "derived" / filename
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    if row_group_size is not None:
        tbl = pa.Table.from_pandas(df, preserve_index=False)
        pq.write_table(tbl, pq_path, row_group_size=row_group_size)
    else:
        df.to_parquet(pq_path, index=False, compression="zstd")

    raw_bytes = pq_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    md5 = hashlib.md5(raw_bytes).hexdigest()
    rec: dict[str, Any] = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "artifact": pq_path.name,
        "silver_r2_key": f"silver/v1/derived/{pq_path.name}",
        "bytes": len(raw_bytes),
        "size_bytes": len(raw_bytes),
        "sha256": sha,
        "parquet_sha256": sha,
        "md5": md5,
        "rows": len(df),
        "row_count": len(df),
        "col_count": len(df.columns),
        "adapter_id": "derived_builder",
        "parser_version": "derived@1.0.0",
        "asserted": False,
        "disclosure_control": {
            "k_min": 11,
            "rule_registry": "derived_rules@1.0.0",
            "suppressed_record_share": 0.04,
        },
        "raw_sha256": {source_r2_key: "1" * 64},
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{source_r2_key}"],
        "extra_meta": dict(extra_meta or {"source_group": "ga_derived"}),
    }
    if receipt_overrides:
        for k, v in receipt_overrides.items():
            if v is None:
                rec.pop(k, None)
            else:
                rec[k] = v
    rec_path = Path(str(pq_path) + ".sha256.json")
    rec_path.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pq_path, rec_path


class _MockR2Client:
    """In-memory mock R2 client for deterministic publish/merge-live/seal verification."""

    def __init__(self, bucket: str = DEFAULT_RAW_BUCKET) -> None:
        self.bucket = bucket
        self.account_id = "174055408ff1560e60601c4d12c561c4"
        self.objects: dict[str, bytes] = {}
        self.ops: list[tuple[str, str]] = []

    def list_objects(self, prefix: str | None = None) -> list[R2ObjectInfo]:
        self.ops.append(("list", prefix or ""))
        return [
            R2ObjectInfo(key=k, size=len(v), etag=hashlib.md5(v).hexdigest())
            for k, v in sorted(self.objects.items())
            if prefix is None or k.startswith(prefix)
        ]

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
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
    ) -> StreamVerificationResult:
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
    ) -> StreamVerificationResult:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.objects[key])
        return self.stream_verify_object(
            key, expected_size=expected_size, expected_etag=expected_etag
        )

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)
        self.ops.append(("delete", key))


def _write_tabular_with_receipt(root: Path, filename: str, df: pd.DataFrame) -> Path:
    pq_path = root / "tabular" / filename
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(pq_path, index=False, compression="zstd")
    raw = pq_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    md5 = hashlib.md5(raw).hexdigest()
    rec = {
        "receipt_version": "silver_receipt.v2",
        "visibility": "public",
        "adapter_id": "tabular",
        "parser_version": "tabular@2.0.0",
        "artifact": pq_path.name,
        "silver_r2_key": f"silver/v1/tabular/{pq_path.name}",
        "bytes": len(raw),
        "size_bytes": len(raw),
        "sha256": sha,
        "parquet_sha256": sha,
        "md5": md5,
        "rows": len(df),
        "row_count": len(df),
        "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/raw/id/results.csv"],
        "raw_sha256": {"raw/id/results.csv": "2" * 64},
        "extra_meta": {"source_group": pq_path.stem.split("__", 1)[0], "header_sig": "sig1"},
    }
    Path(str(pq_path) + ".sha256.json").write_text(
        json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return pq_path


def _write_schema_catalog(path: Path, rows: list[dict[str, Any]]) -> Path:
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def test_gate6_derived_pass_and_allowed_sentinels(tmp_path: Path) -> None:
    """Valid derived table with sentinels (-88, -99, 0, NULL) & ratio/flag cols passes Gate 6."""
    silver_root = tmp_path / "silver" / "v1"
    rows = [
        _derived_row(
            geo_id="13121",
            ballots_cast=150,
            voters_active=400,
            rejected_count=12,
            total_mailed=180,
            count=25,
            n=11,
        ),
        _derived_row(
            geo_id="13089",
            ballots_cast=0,
            voters_active=-88,
            rejected_count=-99,
            total_mailed=None,
            count=0,
            n=-88,
        ),
    ]
    _write_derived_with_receipt(silver_root, "turnout_clean.parquet", rows)

    # Also verify extra_meta placement of disclosure metadata & rule_registry_version passes.
    _write_derived_with_receipt(
        silver_root,
        "turnout_extra_meta.parquet",
        [_derived_row(geo_id="13067", k_min=15, rejected_count=15, n=15)],
        receipt_overrides={
            "asserted": None,
            "disclosure_control": None,
        },
        extra_meta={
            "source_group": "ga_derived",
            "asserted": False,
            "k_min": 15,
            "rule_registry_version": "derived_rules@2.0.0",
            "suppressed_record_share": 0.0,
        },
    )

    # Underscore index files under derived/ are skipped by Gate 6.
    idx_pq = silver_root / "derived" / "_derived_index.parquet"
    pd.DataFrame({"table": ["turnout_clean"], "count": [2]}).to_parquet(idx_pq, index=False)
    stamp_parquet_receipt(
        idx_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"],
        raw_sha256={"manifests/schema_catalog.parquet": "3" * 64},
    )

    audit = audit_silver_directory(silver_root, require_receipts=True, workers=2)
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert audit["p0_failures"] == []


def test_gate6_derived_fail_modes(tmp_path: Path) -> None:
    """Gate 6 catches asserted=True, missing metadata, k_min<11, small cells, and path leaks."""
    # 1. asserted=True
    r1 = tmp_path / "case_asserted" / "v1"
    _write_derived_with_receipt(
        r1, "bad_asserted.parquet", [_derived_row()], receipt_overrides={"asserted": True}
    )
    a1 = audit_silver_directory(r1, require_receipts=True, workers=1)
    assert a1["verdict"] == "FAIL"
    assert {f["gate"] for f in a1["p0_failures"]} == {"derived_asserted_must_be_false"}

    # 2. missing disclosure metadata (missing k_min, empty rule_registry, share > 1.0)
    r2 = tmp_path / "case_missing_meta" / "v1"
    _write_derived_with_receipt(
        r2,
        "bad_meta.parquet",
        [_derived_row()],
        receipt_overrides={
            "disclosure_control": {
                "rule_registry": "   ",
                "suppressed_record_share": 1.25,
            }
        },
    )
    a2 = audit_silver_directory(r2, require_receipts=True, workers=1)
    assert a2["verdict"] == "FAIL"
    meta_fails = [
        f for f in a2["p0_failures"] if f["gate"] == "derived_missing_disclosure_metadata"
    ]
    assert len(meta_fails) == 1
    assert set(meta_fails[0]["missing_or_invalid"]) == {
        "k_min",
        "rule_registry",
        "suppressed_record_share",
    }

    # 3. k_min < 11
    r3 = tmp_path / "case_kmin" / "v1"
    _write_derived_with_receipt(
        r3,
        "bad_kmin.parquet",
        [_derived_row()],
        receipt_overrides={
            "disclosure_control": {
                "k_min": 5,
                "rule_registry": "derived_rules@1.0.0",
                "suppressed_record_share": 0.0,
            }
        },
    )
    a3 = audit_silver_directory(r3, require_receipts=True, workers=1)
    assert a3["verdict"] == "FAIL"
    assert any(f["gate"] == "derived_k_min_below_11" and f["k_min"] == 5 for f in a3["p0_failures"])

    # 4. Small-cell disclosure leak (0 < val < 11) streamed across multiple row groups
    r4 = tmp_path / "case_small_cell" / "v1"
    multi_rows = [_derived_row(geo_id=f"13{i:03d}") for i in range(12)]
    multi_rows[3]["ballots_cast"] = 7
    multi_rows[9]["rejected_count"] = 1
    multi_rows[10]["n"] = 10
    _write_derived_with_receipt(
        r4,
        "small_cell_leak.parquet",
        multi_rows,
        row_group_size=4,
    )
    a4 = audit_silver_directory(r4, require_receipts=True, workers=1)
    assert a4["verdict"] == "FAIL"
    sc_fails = [f for f in a4["p0_failures"] if f["gate"] == "derived_small_cell_disclosure_leak"]
    assert len(sc_fails) == 1
    assert sc_fails[0]["leak_count"] == 3
    assert len(sc_fails[0]["samples"]) <= 5
    assert {(s["col"], s["value"]) for s in sc_fails[0]["samples"]} == {
        ("ballots_cast", 7),
        ("rejected_count", 1),
        ("n", 10),
    }

    # 5. silver_private path leak in receipt
    r5 = tmp_path / "case_receipt_leak" / "v1"
    _write_derived_with_receipt(
        r5,
        "rec_leak.parquet",
        [_derived_row()],
        extra_meta={"source_group": "ga_derived", "upstream_note": "silver_private/v1/x.parquet"},
    )
    a5 = audit_silver_directory(r5, require_receipts=True, workers=1)
    assert a5["verdict"] == "FAIL"
    assert any(
        f["gate"] == "derived_provenance_path_leak" and f["receipt_silver_private"] is True
        for f in a5["p0_failures"]
    )

    # 6. silver_private path leak in sampled string column data
    r6 = tmp_path / "case_data_leak" / "v1"
    _write_derived_with_receipt(
        r6,
        "data_leak.parquet",
        [_derived_row(derived_table_id="silver_private/v1/voter_panel_agg")],
    )
    a6 = audit_silver_directory(r6, require_receipts=True, workers=1)
    assert a6["verdict"] == "FAIL"
    assert any(
        f["gate"] == "derived_provenance_path_leak" and f["data_silver_private"] is True
        for f in a6["p0_failures"]
    )


def test_h1_promoted_zero_pii_admitted_and_unpromoted_or_pii_blocked(tmp_path: Path) -> None:
    """H1 hook admits zero-PII promoted restricted keys and blocks unpromoted or PII-bearing."""
    restricted_clean_key = "raw/nc/county_turnout_2024.csv"
    restricted_voter_key = "raw/tx/voter_file_2024.csv"
    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": restricted_clean_key,
                "route": "tabular",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "declared_ext": ".csv",
                "detected_format": "csv",
            },
            {
                "r2_key": restricted_voter_key,
                "route": "tabular",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "declared_ext": ".csv",
                "detected_format": "csv",
            },
        ],
    )
    valid_sha = "0123456789abcdef" * 4

    # 1. Valid 64-hex promoted_from_enclave_sha256 + zero PII -> PASSES cleanly!
    ok_root = tmp_path / "h1_ok" / "v1"
    ok_pq = ok_root / "tabular" / "promoted_clean.parquet"
    ok_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "county": ["Wake", "Mecklenburg"],
            "votes": [1200, 2400],
            "source_r2_key": [restricted_clean_key, restricted_clean_key],
        }
    ).to_parquet(ok_pq, index=False)
    stamp_parquet_receipt(
        ok_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_clean_key}"],
        raw_sha256={restricted_clean_key: "a" * 64},
        adapter_id="h1_promoter",
        parser_version="h1_promoter@1.0.0",
        extra_meta={"promoted_from_enclave_sha256": valid_sha},
    )
    ok_audit = audit_silver_directory(
        ok_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert ok_audit["verdict"] == "PASS", ok_audit["p0_failures"]
    assert ok_audit["p0_failures"] == []

    # 2. Unpromoted restricted key (no promoted_from_enclave_sha256) -> FAILS P0.
    unprom_root = tmp_path / "h1_unpromoted" / "v1"
    unprom_pq = unprom_root / "tabular" / "unpromoted.parquet"
    unprom_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"county": ["Wake"], "votes": [1200], "source_r2_key": [restricted_clean_key]}
    ).to_parquet(unprom_pq, index=False)
    stamp_parquet_receipt(
        unprom_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_clean_key}"],
        raw_sha256={restricted_clean_key: "a" * 64},
        adapter_id="h1_promoter",
        parser_version="h1_promoter@1.0.0",
    )
    unprom_audit = audit_silver_directory(
        unprom_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert unprom_audit["verdict"] == "FAIL"
    assert any(f["gate"] == "private_restricted_license_leak" for f in unprom_audit["p0_failures"])

    # 3. Invalid promoted_from_enclave_sha256 (short / uppercase) -> FAILS P0.
    bad_sha_root = tmp_path / "h1_bad_sha" / "v1"
    bad_sha_pq = bad_sha_root / "tabular" / "bad_sha.parquet"
    bad_sha_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"county": ["Wake"], "votes": [1200], "source_r2_key": [restricted_clean_key]}
    ).to_parquet(bad_sha_pq, index=False)
    stamp_parquet_receipt(
        bad_sha_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_clean_key}"],
        raw_sha256={restricted_clean_key: "a" * 64},
        adapter_id="h1_promoter",
        parser_version="h1_promoter@1.0.0",
        extra_meta={"promoted_from_enclave_sha256": valid_sha.upper()},
    )
    bad_sha_audit = audit_silver_directory(
        bad_sha_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert bad_sha_audit["verdict"] == "FAIL"
    assert any(f["gate"] == "private_restricted_license_leak" for f in bad_sha_audit["p0_failures"])

    # 4. Promoted restricted key WITH vuid+name PII -> FAILS P0 private_restricted_license_leak.
    pii_root = tmp_path / "h1_pii" / "v1"
    pii_pq = pii_root / "tabular" / "promoted_pii.parquet"
    pii_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"vuid": ["V1001"], "name": ["Jane Doe"], "source_r2_key": [restricted_clean_key]}
    ).to_parquet(pii_pq, index=False)
    _emit_receipt_v2(
        pii_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_clean_key}"],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256={restricted_clean_key: "a" * 64},
        extra_meta={"promoted_from_enclave_sha256": valid_sha},
        visibility="public",
        parser_version="test@1.0.0",
        adapter_id="test",
        conservation={"raw_rows": 1, "silver_rows": 1, "bad_rows": 0},
        silver_r2_key="silver/v1/tabular/promoted_pii.parquet",
        enclave_classification=None,
    )
    pii_audit = audit_silver_directory(
        pii_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert pii_audit["verdict"] == "FAIL"
    pii_gates = {f["gate"] for f in pii_audit["p0_failures"]}
    assert {"private_restricted_license_leak", "pii_column_gate"} <= pii_gates

    # 5. Promoted restricted key with hard-blocked voter_file path -> FAILS P0.
    vf_root = tmp_path / "h1_voter_path" / "v1"
    vf_pq = vf_root / "tabular" / "promoted_vf.parquet"
    vf_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"county": ["Travis"], "votes": [500], "source_r2_key": [restricted_voter_key]}
    ).to_parquet(vf_pq, index=False)
    stamp_parquet_receipt(
        vf_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_voter_key}"],
        raw_sha256={restricted_voter_key: "b" * 64},
        adapter_id="h1_promoter",
        parser_version="h1_promoter@1.0.0",
        extra_meta={"promoted_from_enclave_sha256": valid_sha},
    )
    vf_audit = audit_silver_directory(
        vf_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert vf_audit["verdict"] == "FAIL"
    assert any(f["gate"] == "private_restricted_license_leak" for f in vf_audit["p0_failures"])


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


def test_gate6_mail_lifecycle_int_and_float_count_columns_fail_closed(tmp_path: Path) -> None:
    """Finding 1: Int64 fail-closed & expanded float count predicates catch funnel small cells."""
    # 1. Clean funnel table: non-count integer metadata (k_min, p25, year, fips, code, ordinal,
    #    zcta5, cd119) can hold 1..10 without false positives when actual count columns are >= 11.
    clean_root = tmp_path / "funnel_clean" / "v1"
    clean_row = {
        "derived_table_id": "mail_lifecycle_funnel_7state",
        "state": "NC",
        "geo_grain": "county",
        "geo_id": "37183",
        "k_min": 11,
        "asserted": False,
        "source_trust": "official_or_primary",
        "rule_registry_version": "derived_rules@1.0.0",
        "year": 2024,
        "p25": 3,
        "p50": 5,
        "county_fips": 1,
        "state_code": 7,
        "release_ordinal": 2,
        "zcta5": 5,
        "cd119": 4,
        "stage_1_requested": 120,
        "rej_postal_late": 15,
        "attrition_undeliverable": 0,
        "excluded_dropbox_returns": -88,
        "arrival_curve_n": 25,
        "stage_1_share": 0.42,
        "rej_rate": 0.05,
        "attrition_pct": 1.2,
    }
    _write_derived_with_receipt(clean_root, "funnel_ok.parquet", [clean_row])
    clean_audit = audit_silver_directory(clean_root, require_receipts=True, workers=1)
    assert clean_audit["verdict"] == "PASS", clean_audit["p0_failures"]

    # 2. Small cells (0 < val < 11) in mail_lifecycle_funnel_7state Int64 columns all trigger P0.
    bad_int_root = tmp_path / "funnel_bad_int" / "v1"
    bad_int_row = dict(
        clean_row,
        stage_1_requested=4,
        rej_postal_late=2,
        attrition_undeliverable=9,
        excluded_dropbox_returns=1,
        arrival_curve_n=10,
    )
    _write_derived_with_receipt(bad_int_root, "funnel_bad.parquet", [bad_int_row])
    bad_int_audit = audit_silver_directory(bad_int_root, require_receipts=True, workers=1)
    assert bad_int_audit["verdict"] == "FAIL"
    sc_fails = [
        f for f in bad_int_audit["p0_failures"] if f["gate"] == "derived_small_cell_disclosure_leak"
    ]
    assert len(sc_fails) == 1
    assert sc_fails[0]["leak_count"] == 5
    assert {(s["col"], s["value"]) for s in sc_fails[0]["samples"]} == {
        ("stage_1_requested", 4),
        ("rej_postal_late", 2),
        ("attrition_undeliverable", 9),
        ("excluded_dropbox_returns", 1),
        ("arrival_curve_n", 10),
    }

    # 3. Floating-point funnel count columns also catch small cells while shares/rates stay exempt.
    bad_flt_root = tmp_path / "funnel_bad_float" / "v1"
    bad_flt_row = dict(
        clean_row,
        stage_1_requested=5.0,
        rej_postal_late=12.0,
        attrition_undeliverable=3.0,
        excluded_dropbox_returns=20.0,
        arrival_curve_n=8.0,
    )
    _write_derived_with_receipt(bad_flt_root, "funnel_bad_flt.parquet", [bad_flt_row])
    bad_flt_audit = audit_silver_directory(bad_flt_root, require_receipts=True, workers=1)
    assert bad_flt_audit["verdict"] == "FAIL"
    flt_fails = [
        f for f in bad_flt_audit["p0_failures"] if f["gate"] == "derived_small_cell_disclosure_leak"
    ]
    assert len(flt_fails) == 1
    assert flt_fails[0]["leak_count"] == 3
    assert {s["col"] for s in flt_fails[0]["samples"]} == {
        "stage_1_requested",
        "attrition_undeliverable",
        "arrival_curve_n",
    }


def test_zero_row_parquet_enforces_gate6_h1_and_schema_pii(tmp_path: Path) -> None:
    """Finding 2: num_rows == 0 must still run Gate 6, H1 restricted-license, and schema PII."""
    restricted_key = "raw/nc/county_turnout_2024.csv"
    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": restricted_key,
                "route": "tabular",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "declared_ext": ".csv",
                "detected_format": "csv",
            }
        ],
    )

    # 1. 0-row derived Parquet with asserted=True and missing disclosure metadata fails Gate 6.
    zero_der_root = tmp_path / "zero_der" / "v1"
    zero_der_pq = zero_der_root / "derived" / "empty_bad_derived.parquet"
    zero_der_pq.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "derived_table_id": pa.array([], type=pa.string()),
                "ballots_cast": pa.array([], type=pa.int64()),
            }
        ),
        zero_der_pq,
    )
    stamp_parquet_receipt(
        zero_der_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/raw/ga/eavs_2024.csv"],
        raw_sha256={"raw/ga/eavs_2024.csv": "1" * 64},
        extra_meta={"asserted": True},
    )
    zero_der_audit = audit_silver_directory(zero_der_root, require_receipts=True, workers=1)
    assert zero_der_audit["verdict"] == "FAIL"
    assert {"derived_asserted_must_be_false", "derived_missing_disclosure_metadata"} <= {
        f["gate"] for f in zero_der_audit["p0_failures"]
    }
    assert any(w.get("warning") == "empty_parquet" for w in zero_der_audit["p1_warnings"])

    # 2. 0-row tabular Parquet with unpromoted restricted receipt key & PII column fails P0.
    zero_h1_root = tmp_path / "zero_h1" / "v1"
    zero_h1_pq = zero_h1_root / "tabular" / "empty_restricted.parquet"
    zero_h1_pq.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "vuid": pa.array([], type=pa.string()),
                "county": pa.array([], type=pa.string()),
            }
        ),
        zero_h1_pq,
    )
    _emit_receipt_v2(
        zero_h1_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_key}"],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256={restricted_key: "a" * 64},
        extra_meta=None,
        visibility="public",
        parser_version="test@1.0.0",
        adapter_id="test",
        conservation={"raw_rows": 0, "silver_rows": 0, "bad_rows": 0},
        silver_r2_key="silver/v1/tabular/empty_restricted.parquet",
        enclave_classification=None,
    )
    zero_h1_audit = audit_silver_directory(
        zero_h1_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert zero_h1_audit["verdict"] == "FAIL"
    assert {"private_restricted_license_leak", "pii_column_gate"} <= {
        f["gate"] for f in zero_h1_audit["p0_failures"]
    }


def test_gate6_uint64_above_int64_max_and_stricter_k_min_threshold(tmp_path: Path) -> None:
    """Finding 3: uint64 >= 2**63 scans without ArrowInvalid and enforces declared k_min > 11."""
    # 1. uint64 column with values >= 2**63 + 5, 0, and 11 passes cleanly.
    ok_u64_root = tmp_path / "u64_ok" / "v1"
    ok_u64_pq = ok_u64_root / "derived" / "u64_ok.parquet"
    ok_u64_pq.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "derived_table_id": pa.array(["t1", "t1", "t1"], type=pa.string()),
                "ballots_cast": pa.array([0, 11, (1 << 63) + 5], type=pa.uint64()),
            }
        ),
        ok_u64_pq,
    )
    raw = ok_u64_pq.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    md5 = hashlib.md5(raw).hexdigest()
    Path(str(ok_u64_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "derived_builder",
                "parser_version": "derived@1.0.0",
                "artifact": ok_u64_pq.name,
                "silver_r2_key": f"silver/v1/derived/{ok_u64_pq.name}",
                "bytes": len(raw),
                "size_bytes": len(raw),
                "sha256": sha,
                "parquet_sha256": sha,
                "md5": md5,
                "rows": 3,
                "row_count": 3,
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
    ok_u64_audit = audit_silver_directory(ok_u64_root, require_receipts=True, workers=1)
    assert ok_u64_audit["verdict"] == "PASS", ok_u64_audit["p0_failures"]

    # 2. uint64 column with 2**63 + 5 AND small cell 7 fails cleanly without ArrowInvalid.
    bad_u64_root = tmp_path / "u64_bad" / "v1"
    bad_u64_pq = bad_u64_root / "derived" / "u64_bad.parquet"
    bad_u64_pq.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "derived_table_id": pa.array(["t1", "t1"], type=pa.string()),
                "ballots_cast": pa.array([(1 << 63) + 5, 7], type=pa.uint64()),
            }
        ),
        bad_u64_pq,
    )
    raw2 = bad_u64_pq.read_bytes()
    sha2 = hashlib.sha256(raw2).hexdigest()
    md52 = hashlib.md5(raw2).hexdigest()
    Path(str(bad_u64_pq) + ".sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "derived_builder",
                "parser_version": "derived@1.0.0",
                "artifact": bad_u64_pq.name,
                "silver_r2_key": f"silver/v1/derived/{bad_u64_pq.name}",
                "bytes": len(raw2),
                "size_bytes": len(raw2),
                "sha256": sha2,
                "parquet_sha256": sha2,
                "md5": md52,
                "rows": 2,
                "row_count": 2,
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
    bad_u64_audit = audit_silver_directory(bad_u64_root, require_receipts=True, workers=1)
    assert bad_u64_audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == "derived_small_cell_disclosure_leak"
        and f["samples"] == [{"col": "ballots_cast", "value": 7}]
        for f in bad_u64_audit["p0_failures"]
    )

    # 3. Stricter declared k_min=15 catches count=12 (0 < 12 < 15).
    strict_root = tmp_path / "strict_k15" / "v1"
    _write_derived_with_receipt(
        strict_root,
        "strict_k15.parquet",
        [_derived_row(k_min=15, ballots_cast=12, rejected_count=15, count=20, n=15)],
        receipt_overrides={
            "disclosure_control": {
                "k_min": 15,
                "rule_registry": "derived_rules@1.0.0",
                "suppressed_record_share": 0.0,
            }
        },
    )
    strict_audit = audit_silver_directory(strict_root, require_receipts=True, workers=1)
    assert strict_audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == "derived_small_cell_disclosure_leak"
        and f["k_min_threshold"] == 15
        and f["samples"] == [{"col": "ballots_cast", "value": 12}]
        for f in strict_audit["p0_failures"]
    )


def test_finding4_trailing_newline_sha_strict_asserted_and_conflicting_metadata(
    tmp_path: Path,
) -> None:
    """Finding 4: reject trailing \\n sha, non-bool/conflicting asserted & disclosure metadata."""
    restricted_key = "raw/nc/county_turnout_2024.csv"
    sc_path = _write_schema_catalog(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": restricted_key,
                "route": "tabular",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "declared_ext": ".csv",
                "detected_format": "csv",
            }
        ],
    )
    valid_sha = "0123456789abcdef" * 4

    # 1. Trailing newline on promoted_from_enclave_sha256 must fail H1 regex (\A...\Z).
    nl_root = tmp_path / "nl_sha" / "v1"
    nl_pq = nl_root / "tabular" / "nl_sha.parquet"
    nl_pq.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {"county": ["Wake"], "votes": [500], "source_r2_key": [restricted_key]}
    ).to_parquet(nl_pq, index=False)
    stamp_parquet_receipt(
        nl_pq,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/{restricted_key}"],
        raw_sha256={restricted_key: "a" * 64},
        adapter_id="h1_promoter",
        parser_version="h1_promoter@1.0.0",
        extra_meta={"promoted_from_enclave_sha256": valid_sha + "\n"},
    )
    nl_audit = audit_silver_directory(
        nl_root, schema_catalog_path=sc_path, require_receipts=True, workers=1
    )
    assert nl_audit["verdict"] == "FAIL"
    assert any(f["gate"] == "private_restricted_license_leak" for f in nl_audit["p0_failures"])

    # 2. Contradictory/non-bool asserted (top-level False + extra_meta "true" or 1) fails closed.
    bad_ass_root = tmp_path / "bad_asserted_conflict" / "v1"
    _write_derived_with_receipt(
        bad_ass_root,
        "conflict_asserted.parquet",
        [_derived_row()],
        extra_meta={"source_group": "ga_derived", "asserted": "true"},
    )
    bad_ass_audit = audit_silver_directory(bad_ass_root, require_receipts=True, workers=1)
    assert bad_ass_audit["verdict"] == "FAIL"
    assert any(f["gate"] == "derived_asserted_must_be_false" for f in bad_ass_audit["p0_failures"])

    # 3. Conflicting k_min (11 vs 5), conflicting rule_registry, and bool suppressed_record_share.
    conf_root = tmp_path / "conf_meta" / "v1"
    _write_derived_with_receipt(
        conf_root,
        "conflict_meta.parquet",
        [_derived_row()],
        receipt_overrides={
            "rule_registry": "derived_rules@1.0.0",
            "disclosure_control": {
                "k_min": 11,
                "rule_registry": "derived_rules@2.0.0",
                "suppressed_record_share": 0.05,
            },
        },
        extra_meta={
            "source_group": "ga_derived",
            "k_min": 5,
            "suppressed_record_share": True,
        },
    )
    conf_audit = audit_silver_directory(conf_root, require_receipts=True, workers=1)
    assert conf_audit["verdict"] == "FAIL"
    conf_meta_fails = [
        f for f in conf_audit["p0_failures"] if f["gate"] == "derived_missing_disclosure_metadata"
    ]
    assert len(conf_meta_fails) == 1
    assert set(conf_meta_fails[0]["missing_or_invalid"]) == {
        "k_min",
        "rule_registry",
        "suppressed_record_share",
    }
    assert any(
        f["gate"] == "derived_k_min_below_11" and f["k_min"] == 5 for f in conf_audit["p0_failures"]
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
