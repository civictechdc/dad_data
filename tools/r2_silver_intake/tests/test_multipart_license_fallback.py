"""Planted negative-control tests for multipart parent-key fallback and license inheritance."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from h1_fixtures import _MockR2Client, _stage_enclave_object, _write_schema_catalog
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import R2ObjectInfo, StreamVerificationResult
from r2_silver_intake.cli._h1_enclave import _evaluate_one_enclave_artifact
from r2_silver_intake.cli._h1_sources import _infer_source_group
from r2_silver_intake.cli._release_clearance import pre_normalized_entry_denial
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    parent_manifest_license_state,
    promotion_block,
    public_raw_denial,
    resolve_part_license_class,
    resolve_source_catalog_entry,
)
from r2_silver_intake.cli._source_keys import source_id
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.reconcile_raw_archive import reconcile_raw_archive
from r2_silver_intake.common import stamp_parquet_receipt
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.registry import (
    SCHEMA_CATALOG_COLUMNS,
    SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS,
)
from r2_silver_intake.intake.writers import write_schema_catalog

TRAVIS_PARENT = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/travis_2020g_G20CVR_h.zip"
TRAVIS_MANIFEST = f"{TRAVIS_PARENT}.parts.json"
TRAVIS_PART0 = f"{TRAVIS_PARENT}.part000"
TRAVIS_PART1 = f"{TRAVIS_PARENT}.part001"
PUBLIC_LIC = "public_domain_county"


def _hashes(blob: bytes) -> tuple[str, str, int]:
    return hashlib.sha256(blob).hexdigest(), hashlib.md5(blob).hexdigest(), len(blob)


def _part_row(r2_key: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "r2_key": r2_key,
        "license_class": PUBLIC_LIC,
        "route": "skip_ballot_image_parts",
        "detected_format": "skipped",
        "quarantine_reason": "",
        "pii_columns_json": "[]",
    }
    row.update(overrides)
    return row


def _write_promoted_parquet(tmp_path: Path, parent_key: str) -> Path:
    out_dir = tmp_path / "silver" / "tabular"
    out_dir.mkdir(parents=True, exist_ok=True)
    pq_path = out_dir / "travis_counts.parquet"
    pd.DataFrame(
        {
            "state": ["TX", "TX"],
            "county": ["Travis", "Travis"],
            "contest": ["President", "President"],
            "selection": ["Candidate A", "Candidate B"],
            "votes": [100, 120],
            "source_r2_key": [parent_key, parent_key],
        }
    ).to_parquet(pq_path, index=False)
    stamp_parquet_receipt(
        pq_path,
        source_urls=[f"r2://dad-spicygov-raw/{parent_key}"],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256={parent_key: "a" * 64},
        adapter_id="test_tabular",
        parser_version="1.0.0",
        extra_meta={"promoted_from_enclave_sha256": "b" * 64},
        visibility="public",
    )
    return tmp_path / "silver"


def _stage_enclave_travis(client: _MockR2Client, parent_key: str) -> dict[str, Any]:
    return _stage_enclave_object(
        client,
        family="tabular",
        filename="travis_enclave_counts.parquet",
        df=pd.DataFrame({"county": ["Travis"] * 20, "votes": [50] * 20}),
        raw_r2_keys=[parent_key],
    )


def _eval_enclave(
    tmp_path: Path,
    client: _MockR2Client,
    artifact: dict[str, Any],
    catalog_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    sc_path = _write_schema_catalog(tmp_path / "schema_catalog.parquet", catalog_rows)
    lookup = catalog_by_key(pd.read_parquet(sc_path).to_dict("records"))
    return _evaluate_one_enclave_artifact(
        family="tabular",
        artifact=artifact,
        schema_catalog_path=sc_path,
        schema_lookup=lookup,
        client=client,
        out_stage=tmp_path / "stage",
        local_corpora_root=None,
        bucket="dad-spicygov-raw",
        repair_reparse=False,
    )


def _build_reconcile_fixture(
    *,
    parent_manifest_doc: dict[str, Any],
    manifest_objects: list[dict[str, Any]],
    report_items: list[dict[str, Any]],
) -> tuple[list[R2ObjectInfo], Any, dict[str, Any], dict[str, Any]]:
    part0_blob = b"travis-chunk-zero"
    part1_blob = b"travis-chunk-one"
    p0_sha, p0_md5, p0_len = _hashes(part0_blob)
    p1_sha, p1_md5, p1_len = _hashes(part1_blob)
    full_sha, _, full_len = _hashes(part0_blob + part1_blob)

    doc = {
        "chunked_manifest": True,
        "logical_bytes": full_len,
        "original_sha256": full_sha,
        "part_count": 2,
        "parts": [
            {"part_index": 0, "r2_key": TRAVIS_PART0, "bytes": p0_len, "sha256": p0_sha},
            {"part_index": 1, "r2_key": TRAVIS_PART1, "bytes": p1_len, "sha256": p1_sha},
        ],
        **parent_manifest_doc,
    }
    manifest_blob = json.dumps(doc, sort_keys=True).encode("utf-8")
    m_sha, m_md5, m_len = _hashes(manifest_blob)

    blobs = {
        TRAVIS_MANIFEST: manifest_blob,
        TRAVIS_PART0: part0_blob,
        TRAVIS_PART1: part1_blob,
    }
    meta = {
        TRAVIS_MANIFEST: (m_sha, m_md5, m_len),
        TRAVIS_PART0: (p0_sha, p0_md5, p0_len),
        TRAVIS_PART1: (p1_sha, p1_md5, p1_len),
    }

    live = [
        R2ObjectInfo(key=k, size=meta[k][2], etag=meta[k][1])
        for k in (TRAVIS_MANIFEST, TRAVIS_PART0, TRAVIS_PART1)
    ]

    def _fetch(key: str, size: int, etag: str, max_bytes: int) -> StreamVerificationResult:
        sha, md5, sz = meta[key]
        body = blobs[key] if max_bytes > 0 else None
        return StreamVerificationResult(key=key, size=sz, sha256=sha, md5=md5, etag=etag, body=body)

    enriched_existing = []
    for obj in manifest_objects:
        k = obj["r2_key"]
        sha, md5, sz = meta[k]
        enriched_existing.append(
            {
                "category": "raw_tier_bc_fetched",
                "disposition": "standard_raw",
                "bytes": sz,
                "sha256": sha,
                "md5": md5,
                "etag": md5,
                "etag_verified": True,
                **obj,
            }
        )

    enriched_report: dict[str, dict[str, Any]] = {}
    for item in report_items:
        k = item["r2_key"]
        sha, md5, sz = meta[k]
        enriched_report[k] = {
            "status": "uploaded_chunked" if k == TRAVIS_MANIFEST else "uploaded",
            "bytes": sz,
            "sha256": sha,
            "md5": md5,
            "etag": md5,
            **item,
        }

    return live, _fetch, {"objects": enriched_existing}, {"items": enriched_report}


def _run_reconcile_case(
    tmp_path: Path,
    name: str,
    *,
    parent_manifest_doc: dict[str, Any],
    manifest_objects: list[dict[str, Any]],
    report_items: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    live, fetcher, existing, report = _build_reconcile_fixture(
        parent_manifest_doc=parent_manifest_doc,
        manifest_objects=manifest_objects,
        report_items=report_items,
    )
    case_dir = tmp_path / name
    case_dir.mkdir(parents=True, exist_ok=True)
    m_path = case_dir / "manifest.json"
    r_path = case_dir / "report.json"
    m_path.write_text(json.dumps(existing), encoding="utf-8")
    r_path.write_text(json.dumps(report), encoding="utf-8")
    manifest, out_report, _ = reconcile_raw_archive(
        live_objects=live,
        existing_manifest_path=m_path,
        existing_report_path=r_path,
        stream_fetcher=fetcher,
    )
    return manifest, out_report


def test_virtual_parent_resolves_clean_across_all_three_gates(tmp_path: Path) -> None:
    rows = [
        _part_row(TRAVIS_MANIFEST),
        _part_row(TRAVIS_PART0),
        _part_row(TRAVIS_PART1),
    ]
    sc_path = _write_schema_catalog(tmp_path / "sc.parquet", rows)
    catalog = catalog_by_key(pd.read_parquet(sc_path).to_dict("records"))

    resolved = resolve_source_catalog_entry(catalog, source_id(TRAVIS_PARENT))
    assert resolved is not None
    assert resolved["license_class"] == PUBLIC_LIC
    assert promotion_block(TRAVIS_PARENT, resolved) is None
    assert public_raw_denial(TRAVIS_PARENT, source_catalog=catalog) is None

    silver_root = _write_promoted_parquet(tmp_path, TRAVIS_PARENT)
    audit = audit_silver_directory(
        silver_root,
        visibility="public",
        schema_catalog_path=sc_path,
        require_receipts=True,
        workers=1,
    )
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert audit["p0_failures"] == []

    client = _MockR2Client()
    artifact = _stage_enclave_travis(client, TRAVIS_PARENT)
    enclave_res = _eval_enclave(tmp_path / "enclave", client, artifact, rows)
    assert enclave_res["status"] != "excluded", enclave_res


def test_manifest_less_parts_and_incomplete_sets_fail_closed(tmp_path: Path) -> None:
    # Manifest-less .part000 + .part001 (all public) fails closed to None -> unreviewed_license.
    no_man = catalog_by_key([_part_row(TRAVIS_PART0), _part_row(TRAVIS_PART1)])
    assert resolve_source_catalog_entry(no_man, source_id(TRAVIS_PARENT)) is None
    assert promotion_block(TRAVIS_PARENT, None) == "unreviewed_license"

    # Manifest-less parts where one part is restricted STILL surfaces restricted_license.
    no_man_bad = catalog_by_key(
        [
            _part_row(TRAVIS_PART0),
            _part_row(TRAVIS_PART1, license_class=PRIVATE_RESTRICTED_LICENSE),
        ]
    )
    resolved_bad = resolve_source_catalog_entry(no_man_bad, source_id(TRAVIS_PARENT))
    assert resolved_bad is not None
    assert promotion_block(TRAVIS_PARENT, resolved_bad) == "restricted_license"

    # Manifest-only (0 parts) fails closed to None -> unreviewed_license.
    man_only = catalog_by_key([_part_row(TRAVIS_MANIFEST)])
    assert resolve_source_catalog_entry(man_only, source_id(TRAVIS_PARENT)) is None

    # Gap: part000 + part002 without part001 fails closed.
    gapped = catalog_by_key(
        [_part_row(TRAVIS_MANIFEST), _part_row(TRAVIS_PART0), _part_row(f"{TRAVIS_PARENT}.part002")]
    )
    assert resolve_source_catalog_entry(gapped, source_id(TRAVIS_PARENT)) is None

    # Gap with restricted surviving part still surfaces restricted_license.
    gapped_bad = catalog_by_key(
        [
            _part_row(TRAVIS_MANIFEST),
            _part_row(TRAVIS_PART0),
            _part_row(f"{TRAVIS_PARENT}.part002", license_class=PRIVATE_RESTRICTED_LICENSE),
        ]
    )
    assert (
        promotion_block(
            TRAVIS_PARENT, resolve_source_catalog_entry(gapped_bad, source_id(TRAVIS_PARENT))
        )
        == "restricted_license"
    )

    # Declared part_count=3 with only part000/part001 fails closed.
    short_count = {
        source_id(TRAVIS_MANIFEST): {**_part_row(TRAVIS_MANIFEST), "part_count": 3},
        source_id(TRAVIS_PART0): _part_row(TRAVIS_PART0),
        source_id(TRAVIS_PART1): _part_row(TRAVIS_PART1),
    }
    assert resolve_source_catalog_entry(short_count, source_id(TRAVIS_PARENT)) is None

    # Declared parts list missing part002 fails closed.
    short_parts = {
        source_id(TRAVIS_MANIFEST): {
            **_part_row(TRAVIS_MANIFEST),
            "parts": [
                {"part_index": 0, "r2_key": TRAVIS_PART0},
                {"part_index": 1, "r2_key": TRAVIS_PART1},
                {"part_index": 2, "r2_key": f"{TRAVIS_PARENT}.part002"},
            ],
        },
        source_id(TRAVIS_PART0): _part_row(TRAVIS_PART0),
        source_id(TRAVIS_PART1): _part_row(TRAVIS_PART1),
    }
    assert resolve_source_catalog_entry(short_parts, source_id(TRAVIS_PARENT)) is None

    # .manifest.json restricted sibling blocks parent (and clean .manifest.json + parts passes).
    alt_manifest = f"{TRAVIS_PARENT}.manifest.json"
    bad_alt = catalog_by_key(
        [
            _part_row(alt_manifest, license_class=PRIVATE_RESTRICTED_LICENSE),
            _part_row(TRAVIS_PART0),
        ]
    )
    assert (
        promotion_block(
            TRAVIS_PARENT, resolve_source_catalog_entry(bad_alt, source_id(TRAVIS_PARENT))
        )
        == "restricted_license"
    )
    good_alt = catalog_by_key([_part_row(alt_manifest), _part_row(TRAVIS_PART0)])
    assert (
        promotion_block(
            TRAVIS_PARENT, resolve_source_catalog_entry(good_alt, source_id(TRAVIS_PARENT))
        )
        is None
    )

    # Mixed-case .PART001 restricted sibling is caught; prefix collisions are ignored.
    mixed_case = {
        TRAVIS_MANIFEST: _part_row(TRAVIS_MANIFEST),
        TRAVIS_PART0: _part_row(TRAVIS_PART0),
        f"{TRAVIS_PARENT}.PART001": _part_row(
            f"{TRAVIS_PARENT}.PART001", license_class=PRIVATE_RESTRICTED_LICENSE
        ),
        f"{TRAVIS_PARENT}.part000.extra": _part_row(
            f"{TRAVIS_PARENT}.part000.extra", license_class=PRIVATE_RESTRICTED_LICENSE
        ),
    }
    assert (
        promotion_block(
            TRAVIS_PARENT, resolve_source_catalog_entry(mixed_case, source_id(TRAVIS_PARENT))
        )
        == "restricted_license"
    )

    prefix_only = {
        TRAVIS_MANIFEST: _part_row(TRAVIS_MANIFEST),
        TRAVIS_PART0: _part_row(TRAVIS_PART0),
        f"{TRAVIS_PARENT}.part000.extra": _part_row(
            f"{TRAVIS_PARENT}.part000.extra", license_class=PRIVATE_RESTRICTED_LICENSE
        ),
        f"{TRAVIS_PARENT}2.part000": _part_row(
            f"{TRAVIS_PARENT}2.part000", license_class=PRIVATE_RESTRICTED_LICENSE
        ),
    }
    resolved_clean = resolve_source_catalog_entry(prefix_only, source_id(TRAVIS_PARENT))
    assert resolved_clean is not None
    assert promotion_block(TRAVIS_PARENT, resolved_clean) is None
    # Key already ending in .manifest.json never falls back.
    assert resolve_source_catalog_entry(good_alt, f"{source_id(TRAVIS_PARENT)}.parts.json") is None
    # Non-ASCII digits in suffix are NOT matched as part indices.
    unicode_part = {
        TRAVIS_MANIFEST: _part_row(TRAVIS_MANIFEST),
        f"{TRAVIS_PARENT}.part٠": _part_row(f"{TRAVIS_PARENT}.part٠"),
    }
    assert resolve_source_catalog_entry(unicode_part, source_id(TRAVIS_PARENT)) is None
    # _infer_source_group and pre_normalized_entry_denial honor multipart fallback.
    sc_path = _write_schema_catalog(
        tmp_path / "sc_sg.parquet",
        [
            _part_row(TRAVIS_MANIFEST, source_group="tier7_hcr_gov_cvr_tx"),
            _part_row(TRAVIS_PART0, source_group="tier7_hcr_gov_cvr_tx"),
        ],
    )
    sg_lookup = catalog_by_key(pd.read_parquet(sc_path).to_dict("records"))
    assert _infer_source_group("silver/t.parquet", [TRAVIS_PARENT], None, sg_lookup) == (
        "tier7_hcr_gov_cvr_tx"
    )
    bad_lookup = catalog_by_key(
        [
            _part_row(TRAVIS_MANIFEST),
            _part_row(TRAVIS_PART0),
            _part_row(TRAVIS_PART1, license_class=PRIVATE_RESTRICTED_LICENSE),
        ]
    )
    assert (
        pre_normalized_entry_denial(
            {"r2_key": TRAVIS_PARENT, "license_class": PUBLIC_LIC},
            schema_lookup=bad_lookup,
            manifest_lookup=None,
            excluded_silver_keys=(),
        )
        == "restricted_license"
    )


def test_license_conflicts_non_mapping_and_pd_na_fail_closed() -> None:
    # Non-PRIVATE_RESTRICTED_LICENSE conflicts (cc_by_nc_4_0 / unknown) NEVER inherit public.
    for conflict_lic in ("cc_by_nc_4_0", "unknown", "all_rights_reserved"):
        state = parent_manifest_license_state(
            TRAVIS_MANIFEST,
            {"license_class": PUBLIC_LIC},
            {"license_class": conflict_lic},
            {"license_class": PUBLIC_LIC},
        )
        assert state["parent_can_inherit"] is False
        assert state["license_class"] == conflict_lic
        assert (
            resolve_part_license_class(
                {"license_class": PUBLIC_LIC},
                None,
                state,
                allow_public_silver=True,
                fallback_license=PUBLIC_LIC,
            )
            == conflict_lic
        )
        # Restricted slice stays strictly restricted instead of downgrading to unknown/NC.
        assert (
            resolve_part_license_class(
                {"license_class": PRIVATE_RESTRICTED_LICENSE},
                None,
                state,
                allow_public_silver=True,
                fallback_license=PUBLIC_LIC,
            )
            == PRIVATE_RESTRICTED_LICENSE
        )

    # parts_doc (sources[2]) disposition hold blocks inheritance even when sources[0..1] are clean.
    doc_hold = parent_manifest_license_state(
        TRAVIS_MANIFEST,
        {"license_class": PUBLIC_LIC},
        {"license_class": PUBLIC_LIC},
        {"license_class": PUBLIC_LIC, "disposition": "quarantine_unreviewed"},
    )
    assert doc_hold["parent_can_inherit"] is False

    # pd.NA scalars never crash or masquerade as "nan"/"<na>" licenses/PII.
    na_state = parent_manifest_license_state(
        TRAVIS_MANIFEST,
        {"license_class": pd.NA, "pii_columns_json": pd.NA},
        {"license_class": PUBLIC_LIC, "route": pd.NA, "quarantine_reason": pd.NA},
    )
    assert na_state["license_class"] == PUBLIC_LIC
    assert na_state["parent_can_inherit"] is True
    assert (
        resolve_part_license_class(
            {"license_class": pd.NA, "pii_columns_json": pd.NA},
            {"license_class": PRIVATE_RESTRICTED_LICENSE},
            na_state,
            allow_public_silver=True,
            fallback_license="",
        )
        == PUBLIC_LIC
    )

    # Corrupt None / non-Mapping entries in source_catalog fail closed (never crash or skip).
    corrupt_exact: dict[str, Any] = {source_id(TRAVIS_PARENT): None}
    assert resolve_source_catalog_entry(corrupt_exact, source_id(TRAVIS_PARENT)) == {
        "disposition": "quarantine_unreviewed"
    }
    corrupt_sibling: dict[str, Any] = {
        source_id(TRAVIS_MANIFEST): _part_row(TRAVIS_MANIFEST),
        source_id(TRAVIS_PART0): _part_row(TRAVIS_PART0),
        source_id(TRAVIS_PART1): "not-a-mapping",
        123: _part_row(TRAVIS_PART0),  # type: ignore[dict-item]
    }
    assert (
        promotion_block(
            TRAVIS_PARENT, resolve_source_catalog_entry(corrupt_sibling, source_id(TRAVIS_PARENT))
        )
        == "quarantine_unreviewed"
    )
    assert resolve_source_catalog_entry(None, source_id(TRAVIS_PARENT)) is None


@pytest.mark.parametrize(
    ("bad_overrides", "expected_reason", "expected_gate"),
    [
        (
            {"license_class": PRIVATE_RESTRICTED_LICENSE},
            "restricted_license",
            "private_restricted_license_leak",
        ),
        (
            {
                "license_class": PUBLIC_LIC,
                "route": "unmapped",
                "pii_columns_json": '["voter_name"]',
            },
            "individual_pii_detected",
            "promotion_clearance_missing",
        ),
        (
            {"license_class": PUBLIC_LIC, "route": "quarantine_pii_restricted"},
            "quarantine_unreviewed",
            "promotion_clearance_missing",
        ),
        (
            {"license_class": "unknown"},
            "unreviewed_license",
            "promotion_clearance_missing",
        ),
    ],
)
def test_mixed_restricted_or_pii_part_fails_closed(
    tmp_path: Path,
    bad_overrides: dict[str, Any],
    expected_reason: str,
    expected_gate: str,
) -> None:
    rows = [
        _part_row(TRAVIS_MANIFEST),
        _part_row(TRAVIS_PART0),
        _part_row(TRAVIS_PART1, **bad_overrides),
    ]
    sc_path = _write_schema_catalog(tmp_path / "sc.parquet", rows)
    catalog = catalog_by_key(pd.read_parquet(sc_path).to_dict("records"))

    resolved = resolve_source_catalog_entry(catalog, source_id(TRAVIS_PARENT))
    assert resolved is not None
    assert promotion_block(TRAVIS_PARENT, resolved) == expected_reason
    if expected_reason != "unreviewed_license":
        expected_raw = (
            "ring1_enclave_permanent"
            if expected_reason == "individual_pii_detected"
            else expected_reason
        )
        assert public_raw_denial(TRAVIS_PARENT, source_catalog=catalog) == expected_raw

    silver_root = _write_promoted_parquet(tmp_path, TRAVIS_PARENT)
    audit = audit_silver_directory(
        silver_root,
        visibility="public",
        schema_catalog_path=sc_path,
        require_receipts=True,
        workers=1,
    )
    assert audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == expected_gate and f.get("reason") == expected_reason
        for f in audit["p0_failures"]
    ), audit["p0_failures"]

    client = _MockR2Client()
    artifact = _stage_enclave_travis(client, TRAVIS_PARENT)
    enclave_res = _eval_enclave(tmp_path / "enclave", client, artifact, rows)
    assert enclave_res["status"] == "excluded"
    assert enclave_res["excluded_reason"] == expected_reason


def test_mixed_ring1_flag_and_restricted_manifest_fail_closed() -> None:
    catalog_ring1 = catalog_by_key(
        [
            _part_row(TRAVIS_MANIFEST),
            _part_row(TRAVIS_PART0),
            _part_row(TRAVIS_PART1, ring1_enclave_permanent=True),
        ]
    )
    resolved_ring1 = resolve_source_catalog_entry(catalog_ring1, source_id(TRAVIS_PARENT))
    assert resolved_ring1 is not None
    assert promotion_block(TRAVIS_PARENT, resolved_ring1) in {
        "ring1_enclave_permanent",
        "quarantine_unreviewed",
    }

    catalog_bad_manifest = catalog_by_key(
        [
            _part_row(TRAVIS_MANIFEST, license_class=PRIVATE_RESTRICTED_LICENSE),
            _part_row(TRAVIS_PART0),
            _part_row(TRAVIS_PART1),
        ]
    )
    resolved_bad_manifest = resolve_source_catalog_entry(
        catalog_bad_manifest, source_id(TRAVIS_PARENT)
    )
    assert resolved_bad_manifest is not None
    assert promotion_block(TRAVIS_PARENT, resolved_bad_manifest) == "restricted_license"


def test_orphan_key_and_missing_part_key_fail_closed(tmp_path: Path) -> None:
    missing_parent = "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/does_not_exist_G20CVR_h.zip"
    rows = [_part_row(TRAVIS_MANIFEST), _part_row(TRAVIS_PART0), _part_row(TRAVIS_PART1)]
    sc_path = _write_schema_catalog(tmp_path / "sc.parquet", rows)
    catalog = catalog_by_key(pd.read_parquet(sc_path).to_dict("records"))

    assert resolve_source_catalog_entry(catalog, source_id(missing_parent)) is None
    assert promotion_block(missing_parent, None) == "unreviewed_license"
    # Existing .part001 must not masquerade as missing .part000.
    assert resolve_source_catalog_entry(catalog, source_id(f"{missing_parent}.part000")) is None

    silver_root = _write_promoted_parquet(tmp_path, missing_parent)
    audit = audit_silver_directory(
        silver_root,
        visibility="public",
        schema_catalog_path=sc_path,
        require_receipts=True,
        workers=1,
    )
    assert audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == "promotion_clearance_missing" and f.get("reason") == "unreviewed_license"
        for f in audit["p0_failures"]
    ), audit["p0_failures"]

    client = _MockR2Client()
    artifact = _stage_enclave_travis(client, missing_parent)
    enclave_res = _eval_enclave(tmp_path / "enclave", client, artifact, rows)
    assert enclave_res["status"] == "excluded"
    assert enclave_res["excluded_reason"] == "unreviewed_license"


def test_reconcile_inherits_public_parts_json_and_blocks_unsafe_parts(tmp_path: Path) -> None:
    # 1. Public .parts.json upgrades stale restricted license on clean .part000/.part001.
    manifest, out_report = _run_reconcile_case(
        tmp_path,
        "upgrade",
        parent_manifest_doc={"license_class": PUBLIC_LIC},
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": TRAVIS_PART1, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
        report_items=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": TRAVIS_PART1, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    by_key = {o["r2_key"]: o for o in manifest["objects"]}
    assert by_key[TRAVIS_PART0]["license_class"] == PUBLIC_LIC
    assert by_key[TRAVIS_PART1]["license_class"] == PUBLIC_LIC
    rep_by_key = out_report["items"]
    assert rep_by_key[TRAVIS_PART0]["license_class"] == PUBLIC_LIC
    assert rep_by_key[TRAVIS_PART1]["license_class"] == PUBLIC_LIC

    # 2. Restricted .parts.json NEVER downgrades to public (and locks stale public slices).
    manifest2, _ = _run_reconcile_case(
        tmp_path,
        "restricted_manifest",
        parent_manifest_doc={"license_class": PRIVATE_RESTRICTED_LICENSE},
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": TRAVIS_PART1, "license_class": PUBLIC_LIC},
        ],
        report_items=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    by_key2 = {o["r2_key"]: o for o in manifest2["objects"]}
    assert by_key2[TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE
    assert by_key2[TRAVIS_PART1]["license_class"] == PRIVATE_RESTRICTED_LICENSE

    # 3. Part with PII / ring1_enclave_permanent stays restricted even with public manifest.
    manifest3, _ = _run_reconcile_case(
        tmp_path,
        "part_pii",
        parent_manifest_doc={"license_class": PUBLIC_LIC},
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {
                "r2_key": TRAVIS_PART1,
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "pii_columns_detected": ["voter_name"],
            },
        ],
        report_items=[{"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC}],
    )
    by_key3 = {o["r2_key"]: o for o in manifest3["objects"]}
    assert by_key3[TRAVIS_PART0]["license_class"] == PUBLIC_LIC
    assert by_key3[TRAVIS_PART1]["license_class"] == PRIVATE_RESTRICTED_LICENSE

    # 4. Manifest without explicit license_class never overrides restricted slice via heuristic.
    manifest4, _ = _run_reconcile_case(
        tmp_path,
        "no_explicit_manifest_lic",
        parent_manifest_doc={},
        manifest_objects=[
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
        report_items=[],
    )
    by_key4 = {o["r2_key"]: o for o in manifest4["objects"]}
    assert by_key4[TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE

    # 5. Conflicting manifest sources (existing restricted vs parts_doc public) fail closed.
    manifest5, _ = _run_reconcile_case(
        tmp_path,
        "conflicting_manifest",
        parent_manifest_doc={"license_class": PUBLIC_LIC},
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
        report_items=[{"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC}],
    )
    by_key5 = {o["r2_key"]: o for o in manifest5["objects"]}
    assert by_key5[TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE

    # 6. Restricted live parts_doc upgrades BOTH stale public .parts.json AND its slices.
    manifest6, report6 = _run_reconcile_case(
        tmp_path,
        "restricted_live_parts_doc",
        parent_manifest_doc={"license_class": PRIVATE_RESTRICTED_LICENSE},
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART1, "license_class": PUBLIC_LIC},
        ],
        report_items=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PUBLIC_LIC},
        ],
    )
    by_key6 = {o["r2_key"]: o for o in manifest6["objects"]}
    assert by_key6[TRAVIS_MANIFEST]["license_class"] == PRIVATE_RESTRICTED_LICENSE
    assert by_key6[TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE
    assert by_key6[TRAVIS_PART1]["license_class"] == PRIVATE_RESTRICTED_LICENSE
    assert report6["items"][TRAVIS_MANIFEST]["license_class"] == PRIVATE_RESTRICTED_LICENSE
    assert report6["items"][TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE

    # 7. Restricted disposition in live parts_doc propagates onto .parts.json record too.
    manifest7, _ = _run_reconcile_case(
        tmp_path,
        "restricted_doc_disposition",
        parent_manifest_doc={
            "license_class": PUBLIC_LIC,
            "disposition": "quarantine_unreviewed",
        },
        manifest_objects=[
            {"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC},
            {"r2_key": TRAVIS_PART0, "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
        report_items=[{"r2_key": TRAVIS_MANIFEST, "license_class": PUBLIC_LIC}],
    )
    by_key7 = {o["r2_key"]: o for o in manifest7["objects"]}
    assert by_key7[TRAVIS_MANIFEST]["disposition"] == "quarantine_unreviewed"
    assert by_key7[TRAVIS_PART0]["license_class"] == PRIVATE_RESTRICTED_LICENSE


def test_write_schema_catalog_preserves_23_and_25_column_contracts(tmp_path: Path) -> None:
    base_row: dict[str, Any] = {col: "" for col in SCHEMA_CATALOG_COLUMNS}
    base_row.update(
        {
            "r2_key": TRAVIS_PART0,
            "stored_bytes": 100,
            "raw_bytes": 100,
            "has_bom": False,
            "header_row_index": 0,
            "header_row_span": 1,
            "col_count": 0,
        }
    )

    out_23 = write_schema_catalog(pd.DataFrame([base_row]), tmp_path / "sc23.parquet")
    assert pq.read_table(out_23).column_names == list(SCHEMA_CATALOG_COLUMNS)

    rows_25 = [
        {**base_row, "data_validity_status": "valid", "invalid_data_reason": ""},
        {
            **base_row,
            "r2_key": TRAVIS_PART1,
            "data_validity_status": None,
            "invalid_data_reason": None,
        },
    ]
    out_25 = write_schema_catalog(pd.DataFrame(rows_25), tmp_path / "sc25.parquet")
    t25 = pq.read_table(out_25)
    assert t25.column_names == list(
        SCHEMA_CATALOG_COLUMNS + SCHEMA_CATALOG_OPTIONAL_VALIDITY_COLUMNS
    )
    assert pa.types.is_string(t25.schema.field("data_validity_status").type)
    assert pa.types.is_string(t25.schema.field("invalid_data_reason").type)
    assert t25.column("data_validity_status").to_pylist() == ["valid", None]
    assert t25.column("invalid_data_reason").to_pylist() == ["", None]

    with pytest.raises(ValueError, match="Column contract violation"):
        write_schema_catalog(
            pd.DataFrame([{**base_row, "data_validity_status": "valid"}]),
            tmp_path / "sc24.parquet",
        )
    with pytest.raises(ValueError, match="Column contract violation"):
        write_schema_catalog(
            pd.DataFrame([{**base_row, "unexpected_col": "x"}]),
            tmp_path / "sc_extra.parquet",
        )
