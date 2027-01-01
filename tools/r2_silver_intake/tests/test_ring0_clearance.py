"""Offline promotion and derived count checks using synthetic Parquet and real receipts."""

from __future__ import annotations

import json
from pathlib import Path

from derived_fixtures import _write_derived_with_receipt
from h1_fixtures import (
    _df_to_parquet_bytes,
    _MockR2Client,
    _stage_enclave_object,
    _write_schema_catalog,
)
import numpy as np
import pandas as pd
import pytest

from r2_silver_intake.cli._h1_enclave import _evaluate_one_enclave_artifact
from r2_silver_intake.cli._ring0_clearance import promotion_block, referenced_keys
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.private_silver_promotion import (
    ParquetInspection,
    evaluate_private_silver_artifact,
)
from r2_silver_intake.cli.promote_h1_ring0 import index_pre_normalized_parquets, promote_enclave
from r2_silver_intake.cli.publish_silver_release import (
    PRE_NORMALIZED_SCHEMA_VERSION,
    build_final_silver_catalog,
)
from r2_silver_intake.common import stamp_parquet_receipt
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


@pytest.mark.parametrize(
    ("metadata", "reason"),
    [
        ({"license_class": PRIVATE_RESTRICTED_LICENSE}, "restricted_license"),
        ({"license_class": None}, "unreviewed_license"),
        ({"receipt": {"license_tag": PRIVATE_RESTRICTED_LICENSE}}, "restricted_license"),
        ({"receipt": {"note": "pii=unchecked_binary"}}, "quarantine_unreviewed"),
        ({"license_class": "unknown"}, "unreviewed_license"),
        ({"pii": "unchecked_binary"}, "quarantine_unreviewed"),
        ({"disposition": "quarantine_unreviewed"}, "quarantine_unreviewed"),
        ({"allow_public_silver": False}, "quarantine_unreviewed"),
        ({}, None),
    ],
)
def test_sampled_promotion_checks_every_source(tmp_path: Path, metadata: dict, reason: str | None):
    client = _MockR2Client()
    keys = ["raw/stats/a.csv", "raw/stats/b.csv"]
    metadata = metadata.copy()
    art = _stage_enclave_object(
        client,
        extra_meta=metadata.pop("receipt", None),
        family="tabular",
        filename="priv_tab_counts.parquet",
        df=pd.DataFrame({"county": ["Test"] * 501, "votes": [120] * 501}),
        raw_r2_keys=keys,
    )
    art["raw_r2_keys"] = keys[:1]  # The sibling receipt discloses the second source.
    art["raw_r2_keys_truncated"] = True
    catalog = _write_schema_catalog(
        tmp_path / "catalog.parquet",
        [
            {"r2_key": keys[0]},
            {"r2_key": keys[1], **metadata},
        ],
    )
    stage = tmp_path / "stage"
    report = promote_enclave(
        private_catalog={"families": {"tabular": {"artifacts": [art]}}},
        out_stage=stage,
        report_out=tmp_path / "report.json",
        needs_reparse_out=tmp_path / "reparse.json",
        promoted_private_keys_out=tmp_path / "keys.json",
        schema_catalog_path=catalog,
        client=client,
        limit=1,
        workers=1,
        repair_reparse=True,
    )
    assert report["summary"]["total_evaluated"] == 1
    assert [row["excluded_reason"] for row in report["excluded"]] == ([reason] if reason else [])
    assert len(list(stage.rglob("*.parquet"))) == (0 if reason else 1)
    assert len(list(stage.rglob("*.sha256.json"))) == (0 if reason else 1)


@pytest.mark.parametrize(
    ("issued", "cured", "leaks"),
    [
        (140, 102, {"remaining_attrition", "accepted_without_cure"}),
        (140, 96, {"remaining_attrition"}),
        (146, 102, {"accepted_without_cure"}),
        (146, 96, set()),
    ],
)
def test_gate6_nc_hidden_mail_counts(tmp_path: Path, issued: int, cured: int, leaks: set[str]):
    row = dict(
        derived_table_id="mail_lifecycle_funnel_7state",
        state="NC",
        stage_2_issued=issued,
        stage_3_mailed=issued,
        stage_4_returned=120,
        stage_6b_substituted_in_person=15,
        stage_7_counted=107,
        stage_6a_cured_accepted=float(cured),
        stage_8_rejected_total=13,
    )
    _write_derived_with_receipt(tmp_path, "mail.parquet", [row])
    audit = audit_silver_directory(tmp_path, require_receipts=True, workers=1)
    assert audit["verdict"] == ("FAIL" if leaks else "PASS")
    assert {
        (s["col"], s["value"])
        for f in audit["p0_failures"]
        if f["gate"] == "derived_small_cell_disclosure_leak"
        for s in f["samples"]
    } == {(name, 5) for name in leaks}


@pytest.mark.parametrize(
    "metadata",
    [
        {"license_class": PRIVATE_RESTRICTED_LICENSE},
        {"license_class": ""},
        {"pii": "unchecked_binary", "allow_public_silver": True},
        {"extra_meta": {"disposition": "quarantine_unreviewed"}},
        {"raw_r2_keys_truncated": True},
    ],
)
def test_dry_run_never_recommends_uncleared_artifacts(metadata: dict):
    result = evaluate_private_silver_artifact(
        family="tabular",
        artifact={
            "silver_r2_key": "silver_private/v1/tabular/table.parquet",
            "raw_r2_keys": ["raw/counts.csv"],
            "license_class": "public_domain_state",
            **metadata,
        },
        parquet_inspector=lambda *_: ParquetInspection(columns=("county", "votes"), row_count=20),
    )
    assert result["disposition"] in {"hold_explicit_review", "ring1_permanent_block"}


@pytest.mark.parametrize(
    "metadata",
    [
        {"license_class": PRIVATE_RESTRICTED_LICENSE},
        {"license_class": None},
        {"pii": "unchecked_binary"},
        {"disposition": "quarantine_unreviewed"},
    ],
)
def test_index_and_release_recheck_source_despite_clean_sample(tmp_path: Path, metadata: dict):
    key = "raw/stats/aggregate.parquet"
    source = "raw/stats/inputs.csv"
    client = _MockR2Client()
    sha, _, size = client.put_raw(
        key,
        _df_to_parquet_bytes(
            pd.DataFrame(
                {
                    "county": ["Test"],
                    "votes": [100],
                    "source_r2_key": [key],
                    "_source_r2_key": [source],
                }
            )
        ),
    )
    catalog = _write_schema_catalog(
        tmp_path / "schema.parquet",
        [
            {"r2_key": key, "route": "skip_already_parquet", "stored_bytes": size, "sha256": sha},
            {"r2_key": source, **metadata},
        ],
    )
    result = index_pre_normalized_parquets(
        schema_catalog_path=catalog, out_path=tmp_path / "index.json", client=client, limit=1
    )
    assert not result["admitted"]
    assert result["excluded"][0]["reason"] in {
        "restricted_license",
        "unreviewed_license",
        "quarantine_unreviewed",
    }
    # Supply a prebuilt entry with a public license. Recheck even a source only listed by URL.
    index = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "entries": [
            {
                "r2_key": key,
                "source_urls": [f"r2://test/{source}"],
                "license_class": "public_domain_state",
                "adapter_id": "test",
                "parser_version": "test.v1",
                "parquet_sha256": sha,
            }
        ],
    }
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(ValueError, match="clearance"):
        build_final_silver_catalog(
            silver_v1_root=stage,
            schema_catalog_path=catalog,
            audit_receipt={
                "verdict": "PASS",
                "parquets_audited": 0,
                "p0_failure_count": 0,
                "p1_warning_count": 0,
            },
            odcs_receipt=None,
            pre_normalized_parquets=index,
        )


def test_lineage_source_hold_overrides_public_catalog(tmp_path: Path):
    key = "raw/stats/aggregate.parquet"
    source = "raw/stats/inputs.csv"
    client = _MockR2Client()
    sha, _, size = client.put_raw(key, _df_to_parquet_bytes(pd.DataFrame({"votes": [100]})))
    catalog = _write_schema_catalog(
        tmp_path / "schema.parquet",
        [
            {"r2_key": key, "route": "skip_already_parquet", "stored_bytes": size, "sha256": sha},
            {"r2_key": source},
        ],
    )
    lineage = tmp_path / "lineage.json"
    for status in ("clean", "unchecked_binary"):
        raw = {"r2_key": source, "pii": status}
        lineage.write_text(
            json.dumps({"datasets": {key: {"raw_sources": [raw]}}}), encoding="utf-8"
        )
        report = index_pre_normalized_parquets(
            schema_catalog_path=catalog,
            lineage_json_path=lineage,
            out_path=tmp_path / "index.json",
            client=client,
        )
        if status == "clean":
            assert report["admitted"][0]["r2_key"] == key
        else:
            assert not report["admitted"]
            assert report["excluded"][0]["reason"] == "quarantine_unreviewed"


def _audit_public_counts(
    tmp_path: Path,
    *,
    record: dict | None = None,
    extra: dict | None = None,
    promoted: bool = False,
    include_key: bool = True,
):
    """Write a valid public table. Vary only the review evidence and the promotion stamp."""
    key = "raw/counts.csv"
    root = tmp_path / "v1"
    table = root / "tabular" / "counts.parquet"
    table.parent.mkdir(parents=True, exist_ok=True)
    columns = {"county": ["Test"], "votes": [120]}
    if include_key:
        columns["source_r2_key"] = [key]
    pd.DataFrame(columns).to_parquet(table, index=False)
    meta = dict(extra or {})
    if promoted:
        meta["promoted_from_enclave_sha256"] = "a" * 64
    stamp_parquet_receipt(
        table,
        source_urls=[f"r2://test/{key}"] if include_key else ["https://example.org/counts"],
        raw_sha256={key: "a" * 64} if include_key else {},
        adapter_id="counts",
        parser_version="counts@1.0",
        extra_meta=meta,
    )
    schema = None
    if record is not None:
        schema = _write_schema_catalog(
            tmp_path / "schema_catalog.parquet",
            [
                {"r2_key": key, **record},
                {"r2_key": "raw/secret.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
            ],
        )
    return audit_silver_directory(
        root, schema_catalog_path=schema, visibility="public", require_receipts=True, workers=1
    )


@pytest.mark.parametrize("promoted", [True, False])
def test_audit_checks_restricted_source_in_nested_receipt(tmp_path: Path, promoted: bool):
    report = _audit_public_counts(
        tmp_path,
        record={},
        promoted=promoted,
        extra={"raw_sources": [{"r2_key": "raw/secret.csv"}]},
    )
    assert report["verdict"] == "FAIL"
    assert any(
        f["gate"] == "private_restricted_license_leak" and f["keys"] == ["raw/secret.csv"]
        for f in report["p0_failures"]
    )


def test_reference_aliases_only_count_source_keys():
    assert referenced_keys(
        {
            "raw_r2_key": "raw/top.csv",
            "key": "report",
            "r2_key": "other/output",
            "extra_meta": {
                "raw_sources": [{"r2_key": "raw/a.csv"}, {"key": "silver/v1/result.parquet"}],
                "direct_inputs": [
                    {"key": "raw/b.csv"},
                    {"r2_key": "silver_private/v1/result.parquet"},
                ],
                "raw_inputs": [{"raw_r2_key": "raw/c.csv", "lineage": {"raw_r2_key": "raw/d.csv"}}],
            },
        }
    ) == {f"raw/{name}.csv" for name in ("top", "a", "b", "c", "d")} | {
        "silver_private/v1/result.parquet"
    }


@pytest.mark.parametrize(
    ("record", "extra"),
    [
        (
            {
                "disposition": "quarantine_unreviewed",
                "allow_public_silver": False,
                "pii": "unchecked_binary",
            },
            {"license_tag": PRIVATE_RESTRICTED_LICENSE, "note": "pii=unchecked_binary"},
        ),
        ({"disposition": "quarantine_unreviewed"}, {}),
        ({"route": "ring1_enclave_permanent"}, {}),
        ({"status": "hold_explicit_review"}, {}),
        ({"quarantined": True}, {}),
        ({"quarantine_reason": "manual review"}, {}),
        ({"allow_public_silver": False}, {}),
        ({"pii": "unchecked_binary"}, {}),
        ({"contains_pii": True}, {}),
        (None, {"license_tag": PRIVATE_RESTRICTED_LICENSE}),
        (None, {"license_class": PRIVATE_RESTRICTED_LICENSE}),
        (None, {"note": "pii=unchecked_binary"}),
        (None, {"quarantined": True}),
    ],
)
def test_public_audit_denials_do_not_require_a_promotion_stamp(
    tmp_path: Path, record: dict | None, extra: dict
):
    result = _audit_public_counts(tmp_path, record=record, extra=extra)
    assert result["verdict"] == "FAIL"
    assert any(
        f["gate"] in {"private_restricted_license_leak", "promotion_clearance_missing"}
        for f in result["p0_failures"]
    )


def test_unmarked_public_audit_allows_absent_catalog_but_checks_keyless_receipt(tmp_path: Path):
    assert _audit_public_counts(tmp_path)["verdict"] == "PASS"
    result = _audit_public_counts(
        tmp_path, include_key=False, extra={"note": "pii=unchecked_binary"}
    )
    assert any(f["gate"] == "promotion_clearance_missing" for f in result["p0_failures"])


@pytest.mark.parametrize(
    ("flags", "blocked"),
    [
        ({"quarantined": np.bool_(True)}, True),
        ({"quarantined": np.bool_(False)}, False),
        ({"allow_public_silver": np.bool_(True)}, False),
        ({"allow_public_silver": np.bool_(False)}, True),
        ({"quarantine_reason": float("nan")}, False),
        ({"quarantine_reason": pd.NA}, False),
        ({"quarantine_reason": "  "}, False),
        ({"quarantined": 1}, True),
        ({"quarantined": 0}, False),
        ({"disposition": "permanent_rind_skip"}, True),
    ],
)
def test_pandas_review_flags(flags: dict, blocked: bool):
    record = {"license_class": "public_domain_state", **flags}
    assert promotion_block("raw/counts.csv", record) == (
        "quarantine_unreviewed" if blocked else None
    )


def test_public_audit_clearance_loss_excludes_instead_of_reparsing(tmp_path: Path):
    key = "raw/counts.csv"
    client = _MockR2Client()
    art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_counts.parquet",
        df=pd.DataFrame({"county": ["Test"], "votes": [120]}),
        raw_r2_keys=[key],
    )
    # The sample cleared against the old catalog. The final audit reads a newer hold.
    schema = _write_schema_catalog(
        tmp_path / "schema.parquet", [{"r2_key": key, "disposition": "quarantine_unreviewed"}]
    )
    stage = tmp_path / "stage"
    result = _evaluate_one_enclave_artifact(
        family="tabular",
        artifact=art,
        schema_catalog_path=schema,
        schema_lookup={key: {"license_class": "public_domain_state"}},
        out_stage=stage,
        client=client,
        local_corpora_root=None,
        bucket=client.bucket,
    )
    assert result["status"] == "excluded"
    assert result["excluded_reason"] == "audit_p0_quarantine_or_leak"
    assert result["detail"][0]["gate"] == "promotion_clearance_missing"
    assert not list(stage.rglob("*.parquet"))


@pytest.mark.parametrize("invalid", [float("inf"), 1e25])
def test_gate6_invalid_float_does_not_hide_adjacent_recoverable_count(
    tmp_path: Path, invalid: float
):
    rows = [
        {
            "derived_table_id": "mail_lifecycle_funnel_7state",
            "state": "NC",
            "stage_7_counted": counted,
            "stage_6a_cured_accepted": 102.0,
        }
        for counted in (invalid, 107.0)
    ]
    _write_derived_with_receipt(tmp_path, "mail.parquet", rows)
    result = audit_silver_directory(tmp_path, require_receipts=True, workers=1)
    assert result["verdict"] == "FAIL"
    failures = [
        f for f in result["p0_failures"] if f["gate"] == "derived_small_cell_disclosure_leak"
    ]
    assert failures[0]["samples"] == [{"col": "accepted_without_cure", "value": 5}]
