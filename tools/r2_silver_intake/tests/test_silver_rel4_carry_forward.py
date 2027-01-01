"""Regression tests for Silver Release 4 --merge-live carry-forward blockers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from test_publish_dry_run_merge import (
    _make_cluster_index_bytes,
    _ReadOnlyMockR2Client,
    _snapshot_tree,
)

from r2_silver_intake.cli import DEFAULT_RAW_BUCKET
from r2_silver_intake.cli._release_clearance import is_r2_storage_key, pre_normalized_entry_denial
from r2_silver_intake.cli._release_common import PRE_NORMALIZED_SCHEMA_VERSION
from r2_silver_intake.cli._release_provenance import _validate_pre_normalized_payload
from r2_silver_intake.cli._ring0_clearance import PUBLIC_LICENSE_CLASSES, catalog_by_key
from r2_silver_intake.cli.normalize_r2_silver import TABULAR_INDEX_COLUMNS
from r2_silver_intake.cli.publish_silver_release import (
    build_final_silver_catalog,
    publish_silver_release,
)
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE, is_license_restricted


class _WritableMockR2Client(_ReadOnlyMockR2Client):
    """In-memory R2 fake supporting both reads and live publish writes."""

    def put_file(self, key: str, path: Path, content_type: str = "") -> tuple[str, str, int]:
        self.write_ops.append(("put_file", key))
        return self.put_raw(key, path.read_bytes())

    def put_bytes(self, key: str, data: bytes, content_type: str = "") -> tuple[str, str, int]:
        self.write_ops.append(("put_bytes", key))
        return self.put_raw(key, data)

    def put_json(self, key: str, payload: Any) -> bytes:
        self.write_ops.append(("put_json", key))
        data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        self.put_raw(key, data)
        return data

    def delete_object(self, key: str) -> None:
        self.write_ops.append(("delete_object", key))
        self.objects.pop(key, None)


def _write_schema(path: Path, rows: list[dict[str, Any]]) -> Path:
    defaults = {
        "route": "skip_already_parquet",
        "declared_ext": ".parquet",
        "detected_format": "parquet",
        "license_class": "open_public_gov",
        "stored_bytes": 1024,
        "pii_columns": "[]",
        "quarantine_reason": "",
    }
    df = pd.DataFrame([{**defaults, **row} for row in rows])
    df.to_parquet(path, index=False)
    return path


def _pre_entry(
    r2_key: str,
    *,
    license_class: str = "open_public_gov",
    raw_r2_keys: list[str] | None = None,
    source_urls: list[str] | None = None,
    row_count: int = 100,
    parquet_bytes: int = 2048,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "r2_key": r2_key,
        "source_group": "test_group",
        "license_class": license_class,
        "row_count": row_count,
        "col_count": 2,
        "columns": ["county", "votes"],
        "parquet_bytes": parquet_bytes,
        "parquet_sha256": "a" * 64,
        "parquet_md5": "a" * 32,
        "adapter_id": "pre_normalized_parquet",
        "parser_version": "pre_normalized.v1",
        "raw_r2_keys": ["cumulative_2006-2025.feather"] if raw_r2_keys is None else raw_r2_keys,
        "source_urls": (
            ["https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/TEST"]
            if source_urls is None
            else source_urls
        ),
        "entity_grain": "voter_aggregate",
        **extra,
    }


def _audit_pass() -> dict[str, Any]:
    return {
        "verdict": "PASS",
        "parquets_audited": 0,
        "p0_failure_count": 0,
        "p1_warning_count": 0,
    }


def test_license_invariants_and_cc_by_vs_sage() -> None:
    """Keep private_browser_or_terms_restricted fail-closed; admit cc_by_4_0, hold sage."""
    assert is_license_restricted(PRIVATE_RESTRICTED_LICENSE) is True
    assert PRIVATE_RESTRICTED_LICENSE not in PUBLIC_LICENSE_CLASSES
    assert "cc_by_4_0" in PUBLIC_LICENSE_CLASSES
    assert "academic_public_sage" not in PUBLIC_LICENSE_CLASSES


@pytest.mark.parametrize(
    ("license_class", "bare_sources"),
    [
        ("open_public_gov", ["cumulative_2006-2025.feather", "dataverse_files.zip"]),
        ("public_domain_federal", ["acsdt5y2024-b18101.dat", "fed_2022"]),
        ("cc_by_4_0", ["openelections-data-ky/2020/20201103__ky__general__precinct.csv"]),
        ("open_academic_civic", ["mit_epi_2024_table.csv"]),
    ],
)
def test_bare_non_r2_upstream_filenames_allowed_for_cleared_public_entries(
    tmp_path: Path, license_class: str, bare_sources: list[str]
) -> None:
    key = "companions-cache/eavs_big_harvests/zenodo_22976553/us_county_results_long.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [{"r2_key": key, "license_class": license_class}],
    )
    entry = _pre_entry(key, license_class=license_class, raw_r2_keys=bare_sources)
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) is None

    stage = tmp_path / "stage"
    stage.mkdir()
    catalog = build_final_silver_catalog(
        stage,
        schema_catalog_path=schema_path,
        audit_receipt=_audit_pass(),
        pre_normalized_parquets={
            "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
            "entries": [entry],
        },
    )
    assert catalog["summary"]["pre_normalized_parquet_count"] == 1
    assert catalog["pre_normalized_parquets"]["entries"][0]["r2_key"] == key


@pytest.mark.parametrize(
    ("field", "bad_ref", "expected_reason"),
    [
        ("raw_r2_keys", "me_ab_voter_file.txt", "ring1_enclave_permanent"),
        ("raw_r2_keys", "me_ab_voter%5Ffile.txt", "ring1_enclave_permanent"),
        ("raw_r2_keys", "state_g22_Provisional_by_g22_srprec.zip", "ring1_enclave_permanent"),
        ("raw_r2_keys", "tier1_pa/mail_ballots/x.pdf", "ring1_enclave_permanent"),
        ("raw_r2_keys", "tier1_pa/mail%5Fballots/x.pdf", "ring1_enclave_permanent"),
        ("raw_r2_keys", "raw/unreviewed/foo.csv", "unreviewed_license"),
        ("raw_r2_keys", "RAW/unreviewed/foo.csv", "unreviewed_license"),
        ("raw_r2_keys", "companions-cache/unreviewed/foo.parquet", "unreviewed_license"),
        (
            "raw_r2_keys",
            "dad-spicygov-raw/companions-cache/unreviewed/foo.parquet",
            "unreviewed_license",
        ),
        (
            "raw_r2_keys",
            "dad-spicygov-raw/fetched-tier-bc/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        ("raw_r2_keys", "silver/v1/tabular/foo.parquet", "invalid_silver_source_ref"),
        ("raw_r2_keys", "silver/v1/tabular/cataloged_silver.parquet", "invalid_silver_source_ref"),
        ("raw_r2_keys", "silver_private/v1/tabular/foo.parquet", "ring1_enclave_permanent"),
        ("raw_r2_keys", "silver%5Fprivate/v1/tabular/foo.parquet", "ring1_enclave_permanent"),
        ("raw_r2_keys", "r2://dad-spicygov-raw/unreviewed_bare.csv", "unreviewed_license"),
        ("source_urls", "r2://dad-spicygov-raw/unreviewed_bare.csv", "unreviewed_license"),
        ("source_urls", "s3://bucket/unreviewed_bare.csv", "unreviewed_license"),
        ("source_urls", "r2%3A%2F%2Fdad-spicygov-raw/unreviewed_bare.csv", "unreviewed_license"),
        ("raw_r2_keys", "catalog_restricted.csv", "restricted_license"),
        ("raw_r2_keys", "catalog_unreviewed.csv", "unreviewed_license"),
        ("raw_r2_keys", "bare_outer.zip::catalog_unreviewed.csv", "unreviewed_license"),
        ("raw_r2_keys", "bare_outer.zip::catalog_sage.csv", "unreviewed_license"),
        ("raw_r2_keys", "bare_outer.zip!/catalog_unreviewed.csv", "unreviewed_license"),
    ],
)
def test_bare_and_r2_provenance_negative_controls_fail_closed(
    tmp_path: Path, field: str, bad_ref: str, expected_reason: str
) -> None:
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "catalog_restricted.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": "catalog_unreviewed.csv", "license_class": None},
            {"r2_key": "catalog_sage.csv", "license_class": "academic_public_sage"},
            {
                "r2_key": "silver/v1/tabular/cataloged_silver.parquet",
                "license_class": "open_public_gov",
            },
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    overrides: dict[str, Any] = {"raw_r2_keys": ["cumulative_2006-2025.feather"]}
    if field == "raw_r2_keys":
        overrides["raw_r2_keys"] = [bad_ref]
    else:
        overrides["source_urls"] = [bad_ref]
    entry = _pre_entry(key, license_class="open_public_gov", **overrides)

    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == expected_reason

    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(ValueError, match="clearance|silver_private"):
        build_final_silver_catalog(
            stage,
            schema_catalog_path=schema_path,
            audit_receipt=_audit_pass(),
            pre_normalized_parquets={
                "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
                "entries": [entry],
            },
        )


def test_is_r2_storage_key_classification() -> None:
    assert is_r2_storage_key("raw/unreviewed/foo.csv") is True
    assert is_r2_storage_key("companions-cache/foo.parquet") is True
    assert is_r2_storage_key("dad-spicygov-raw/companions-cache/unreviewed/foo.parquet") is True
    assert is_r2_storage_key("dad-spicygov-raw/fetched-tier-bc/unreviewed/foo.csv") is True
    assert is_r2_storage_key("silver/v1/tabular/a.parquet") is True
    assert is_r2_storage_key("bare_name.csv", has_bucket_scheme=True) is True
    assert is_r2_storage_key("cumulative_2006-2025.feather") is False
    assert is_r2_storage_key("openelections-data-ky/2020/precinct.csv") is False


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        ("https://example.org/raw/unreviewed/foo.csv", "unreviewed_license"),
        ("https://example.org/raw/unreviewed/in_cat_unrev.csv", "unreviewed_license"),
        ("https://example.org/raw/unreviewed/in_cat_sage.csv", "unreviewed_license"),
        (
            "https://dad.spicygov.ai/silver/v1/tabular/denied_grp__sig2.parquet",
            "excluded_upstream_silver_input",
        ),
        ("https://example.org/silver/v1/tabular/bad.parquet", "invalid_silver_source_ref"),
        ("gs://silver/v1/tabular/bad.parquet", "invalid_silver_source_ref"),
        ("gs://bucket/raw/unreviewed/foo.csv", "unreviewed_license"),
        (
            "https://proxy.example/fetch?src=https://cdn.example/silver/v1/tabular/bad.parquet",
            "invalid_silver_source_ref",
        ),
        (
            "https://proxy.example/fetch?key=raw/unreviewed/in_cat_unrev.csv",
            "unreviewed_license",
        ),
    ],
)
def test_r1_f1_non_bucket_url_license_and_silver_refs_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """R1 Finding 1: non-bucket URLs cannot smuggle unreviewed R2 or Silver sources."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "raw/unreviewed/in_cat_unrev.csv", "license_class": None},
            {"r2_key": "raw/unreviewed/in_cat_sage.csv", "license_class": "academic_public_sage"},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    excluded = frozenset({"silver/v1/tabular/denied_grp__sig2.parquet"})

    entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["cumulative_2006-2025.feather"],
        source_urls=[bad_url],
    )
    assert (
        pre_normalized_entry_denial(entry, schema_lookup=lookup, excluded_silver_keys=excluded)
        == expected_reason
    )

    # GitHub raw file URLs remain safe when not pointing to catalog-held or Silver paths.
    github_entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["openelections-data-ky/2020/20201103__ky__general__precinct.csv"],
        source_urls=["https://github.com/openelections/openelections-data-ky/raw/master/data.csv"],
    )
    assert (
        pre_normalized_entry_denial(
            github_entry, schema_lookup=lookup, excluded_silver_keys=excluded
        )
        is None
    )


def test_r1_f4_pre_agg_summary_still_enforces_rind_and_archive_manifest_holds(
    tmp_path: Path,
) -> None:
    """R1 Finding 4: pre-agg suffix cannot bypass permanent rind or enclosing archive holds."""
    rind_key = "raw/fetched-tier-bc/openstates_pgdump/test_summary.parquet"
    archive_key = "raw/locked_archive.zip::test_summary.parquet"
    legit_k11 = "companions-cache/eavs_big_harvests/w5/nc_voter_roll_churn_k11.parquet"

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": rind_key, "license_class": "open_public_gov"},
            {"r2_key": archive_key, "license_class": "open_public_gov"},
            {"r2_key": legit_k11, "license_class": "public_domain_state"},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    manifest_lookup = catalog_by_key(
        [{"r2_key": "raw/locked_archive.zip", "disposition": "ring1_enclave_permanent"}]
    )

    assert (
        pre_normalized_entry_denial(
            _pre_entry(rind_key, license_class="open_public_gov", raw_r2_keys=["clean.csv"]),
            schema_lookup=lookup,
            manifest_lookup=manifest_lookup,
        )
        == "permanent_rind_skip"
    )
    assert (
        pre_normalized_entry_denial(
            _pre_entry(archive_key, license_class="open_public_gov", raw_r2_keys=["clean.csv"]),
            schema_lookup=lookup,
            manifest_lookup=manifest_lookup,
        )
        == "ring1_enclave_permanent"
    )
    assert (
        pre_normalized_entry_denial(
            _pre_entry(
                legit_k11,
                license_class="public_domain_state",
                raw_r2_keys=["ncvoter_statewide_summary.csv"],
            ),
            schema_lookup=lookup,
            manifest_lookup=manifest_lookup,
        )
        is None
    )


def test_merge_live_filters_live_pre_normalized_entries_while_new_index_stays_fail_closed(
    tmp_path: Path,
) -> None:
    """Blocker 1 + 2: --merge-live evicts uncleared live pre-normalized entries cleanly."""
    client = _ReadOnlyMockR2Client()

    good_ces = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    good_zenodo = (
        "companions-cache/eavs_big_harvests/zenodo_22976553/us_county_results_long.parquet"
    )
    bad_restricted = "companions-cache/eavs_big_harvests/w5/restricted_terms.parquet"
    bad_sage = "companions-cache/eavs_big_harvests/pr_sage_2024.parquet"
    bad_voter_src = "companions-cache/eavs_big_harvests/w5/me_summary.parquet"
    bad_prov_src = "companions-cache/eavs_big_harvests/w5/ca_prov_summary.parquet"
    bad_pa_mail = "companions-cache/eavs_big_harvests/w5/pa_mail_summary.parquet"
    bad_unrev_raw = "companions-cache/eavs_big_harvests/w5/unreviewed_raw_ref.parquet"
    bad_manifest_hold = "companions-cache/eavs_big_harvests/w5/manifest_latched.parquet"
    bad_priv_ref = "companions-cache/eavs_big_harvests/w5/private_enclave_ref.parquet"

    pre_entries = [
        _pre_entry(
            good_ces,
            license_class="open_public_gov",
            raw_r2_keys=[
                "cumulative_2006-2025.feather",
                "dataverse_files.zip",
                "acsdt5y2024-b18101.dat",
                "fed_2022",
            ],
            row_count=500,
            parquet_bytes=4096,
        ),
        _pre_entry(
            good_zenodo,
            license_class="cc_by_4_0",
            raw_r2_keys=["openelections-data-ky/2020/20201103__ky__general__precinct.csv"],
            row_count=300,
            parquet_bytes=2048,
        ),
        _pre_entry(
            bad_restricted,
            license_class=PRIVATE_RESTRICTED_LICENSE,
            row_count=11,
        ),
        _pre_entry(
            bad_sage,
            license_class="academic_public_sage",
            row_count=22,
        ),
        _pre_entry(
            bad_voter_src,
            license_class="open_public_gov",
            raw_r2_keys=["me_ab_voter_file.txt"],
            row_count=33,
        ),
        _pre_entry(
            bad_prov_src,
            license_class="open_public_gov",
            raw_r2_keys=["state_g22_Provisional_by_g22_srprec.zip"],
            row_count=44,
        ),
        _pre_entry(
            bad_pa_mail,
            license_class="open_public_gov",
            raw_r2_keys=["tier1_pa/mail_ballots/x.pdf"],
            row_count=55,
        ),
        _pre_entry(
            bad_unrev_raw,
            license_class="open_public_gov",
            raw_r2_keys=["raw/unreviewed/foo.csv"],
            row_count=66,
        ),
        _pre_entry(
            bad_manifest_hold,
            license_class="open_public_gov",
            raw_r2_keys=["clean_upstream.csv"],
            row_count=77,
        ),
        _pre_entry(
            bad_priv_ref,
            license_class="open_public_gov",
            raw_r2_keys=["silver_private/v1/tabular/secret.parquet"],
            row_count=88,
        ),
    ]

    live_catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": DEFAULT_RAW_BUCKET,
        "release_ordinal": 3,
        "pre_normalized_parquets": {
            "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
            "generated_at_utc": "2026-12-30T00:00:00Z",
            "summary": {
                "admitted_count": len(pre_entries),
                "admitted_rows": sum(e["row_count"] for e in pre_entries),
                "admitted_bytes": sum(e["parquet_bytes"] for e in pre_entries),
                "excluded_count": 0,
                "excluded_by_reason": {},
            },
            "entries": pre_entries,
        },
        "families": {},
        "derived_families": {},
    }
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(live_catalog).encode("utf-8"))
    client.put_raw(
        "manifests/raw_archive_manifest.v1.json",
        json.dumps(
            {
                "objects": [
                    {
                        "r2_key": bad_manifest_hold,
                        "disposition": "ring1_enclave_permanent",
                    }
                ]
            }
        ).encode("utf-8"),
    )

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": good_ces, "license_class": "open_public_gov"},
            {"r2_key": good_zenodo, "license_class": "cc_by_4_0"},
            {"r2_key": bad_restricted, "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": bad_sage, "license_class": "academic_public_sage"},
            {"r2_key": bad_voter_src, "license_class": "open_public_gov"},
            {"r2_key": bad_prov_src, "license_class": "open_public_gov"},
            {"r2_key": bad_pa_mail, "license_class": "open_public_gov"},
            {"r2_key": bad_unrev_raw, "license_class": "open_public_gov"},
            {"r2_key": bad_manifest_hold, "license_class": "open_public_gov"},
            {"r2_key": bad_priv_ref, "license_class": "open_public_gov"},
        ],
    )

    empty_stage = tmp_path / "empty_stage"
    empty_stage.mkdir()
    out_cat = tmp_path / "out" / "silver_catalog.v1.json"

    res = publish_silver_release(
        silver_v1_root=empty_stage,
        schema_catalog_path=schema_path,
        out_catalog_path=out_cat,
        client=client,
        dry_run=True,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert client.write_ops == []
    assert res["release_ordinal"] == 4

    cat = json.loads(out_cat.read_text(encoding="utf-8"))
    kept_keys = [e["r2_key"] for e in cat["pre_normalized_parquets"]["entries"]]
    assert kept_keys == sorted([good_ces, good_zenodo])
    assert cat["summary"]["pre_normalized_parquet_count"] == 2
    assert cat["summary"]["pre_normalized_row_count"] == 800
    assert cat["pre_normalized_parquets"]["summary"]["excluded_count"] == 8
    assert "silver_private" not in json.dumps(cat)

    excl_by_key = {e["r2_key"]: e for e in cat["carry_forward_exclusions"]}
    assert excl_by_key == {
        bad_restricted: {
            "r2_key": bad_restricted,
            "family": "pre_normalized_parquets",
            "row_count": 11,
            "reason": "restricted_license",
        },
        bad_sage: {
            "r2_key": bad_sage,
            "family": "pre_normalized_parquets",
            "row_count": 22,
            "reason": "unreviewed_license",
        },
        bad_voter_src: {
            "r2_key": bad_voter_src,
            "family": "pre_normalized_parquets",
            "row_count": 33,
            "reason": "ring1_enclave_permanent",
        },
        bad_prov_src: {
            "r2_key": bad_prov_src,
            "family": "pre_normalized_parquets",
            "row_count": 44,
            "reason": "ring1_enclave_permanent",
        },
        bad_pa_mail: {
            "r2_key": bad_pa_mail,
            "family": "pre_normalized_parquets",
            "row_count": 55,
            "reason": "ring1_enclave_permanent",
        },
        bad_unrev_raw: {
            "r2_key": bad_unrev_raw,
            "family": "pre_normalized_parquets",
            "row_count": 66,
            "reason": "unreviewed_license",
        },
        bad_manifest_hold: {
            "r2_key": bad_manifest_hold,
            "family": "pre_normalized_parquets",
            "row_count": 77,
            "reason": "ring1_enclave_permanent",
        },
        bad_priv_ref: {
            "r2_key": bad_priv_ref,
            "family": "pre_normalized_parquets",
            "row_count": 88,
            "reason": "ring1_enclave_permanent",
        },
    }

    # Submitting the SAME uncleared entries via --pre-normalized-index MUST still fail closed!
    for bad_entry in pre_entries[2:]:
        bad_index_path = tmp_path / f"bad_{Path(bad_entry['r2_key']).stem}.json"
        bad_index_path.write_text(
            json.dumps({"schema_version": PRE_NORMALIZED_SCHEMA_VERSION, "entries": [bad_entry]}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="clearance|silver_private"):
            publish_silver_release(
                silver_v1_root=empty_stage,
                schema_catalog_path=schema_path,
                out_catalog_path=tmp_path / "fail.json",
                client=client,
                pre_normalized_index_path=bad_index_path,
                dry_run=True,
                merge_live=True,
                run_odcs_gate=False,
            )

    # _validate_pre_normalized_payload stays strictly fail-closed directly too.
    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(
            {"schema_version": PRE_NORMALIZED_SCHEMA_VERSION, "entries": [pre_entries[2]]}
        )


def _seed_live_tabular_with_exclusion(
    client: _ReadOnlyMockR2Client, *, include_keep: bool
) -> tuple[str | None, str, str]:
    clear_raw = "raw/tx/counts.csv"
    restricted_raw = "raw/fetched-tier-bc/pa_voter_file/report.csv"

    artifacts: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []
    keep_key: str | None = None

    if include_keep:
        keep_key = "silver/v1/tabular/keep_grp__sig1.parquet"
        k_sha, k_md5, k_sz = client.put_raw(keep_key, b"synthetic keep parquet")
        artifacts.append(
            {
                "silver_r2_key": keep_key,
                "receipt_r2_key": f"{keep_key}.sha256.json",
                "adapter_id": "tabular_adapter",
                "parser_version": "tabular@2.0.0",
                "raw_r2_key_count": 1,
                "raw_r2_keys": [clear_raw],
                "raw_r2_keys_truncated": False,
                "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{clear_raw}"],
                "entity_grain": "voter_aggregate",
                "source_trust": "official_or_primary",
                "parquet_bytes": k_sz,
                "parquet_sha256": k_sha,
                "parquet_md5": k_md5,
                "row_count": 10,
                "col_count": 2,
            }
        )
        index_rows.append(
            {
                "source_group": "keep_grp",
                "header_sig": "sig1",
                "silver_r2_key": keep_key,
                "parquet_sha256": k_sha,
                "parquet_bytes": k_sz,
                "row_count": 10,
                "col_count": 2,
                "source_file_count": 1,
                "source_r2_keys_json": json.dumps([clear_raw]),
            }
        )

    denied_key = "silver/v1/tabular/denied_grp__sig2.parquet"
    d_sha, d_md5, d_sz = client.put_raw(denied_key, b"synthetic denied parquet")
    artifacts.append(
        {
            "silver_r2_key": denied_key,
            "receipt_r2_key": f"{denied_key}.sha256.json",
            "adapter_id": "tabular_adapter",
            "parser_version": "tabular@2.0.0",
            "raw_r2_key_count": 1,
            "raw_r2_keys": [restricted_raw],
            "raw_r2_keys_truncated": False,
            "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/{restricted_raw}"],
            "entity_grain": "voter_aggregate",
            "source_trust": "official_or_primary",
            "parquet_bytes": d_sz,
            "parquet_sha256": d_sha,
            "parquet_md5": d_md5,
            "row_count": 25,
            "col_count": 2,
        }
    )
    index_rows.append(
        {
            "source_group": "denied_grp",
            "header_sig": "sig2",
            "silver_r2_key": denied_key,
            "parquet_sha256": d_sha,
            "parquet_bytes": d_sz,
            "row_count": 25,
            "col_count": 2,
            "source_file_count": 1,
            "source_r2_keys_json": json.dumps([restricted_raw]),
        }
    )

    idx_key = "silver/v1/tabular/_tabular_cluster_index.parquet"
    idx_bytes = _make_cluster_index_bytes(index_rows, silver_r2_key=idx_key)
    i_sha, i_md5, i_sz = client.put_raw(idx_key, idx_bytes)
    artifacts.append(
        {
            "silver_r2_key": idx_key,
            "receipt_r2_key": f"{idx_key}.sha256.json",
            "adapter_id": "cluster_index",
            "parser_version": "silver_cluster_index.v2",
            "raw_r2_key_count": 1,
            "raw_r2_keys": ["manifests/schema_catalog.parquet"],
            "raw_r2_keys_truncated": False,
            "source_urls": [f"r2://{DEFAULT_RAW_BUCKET}/manifests/schema_catalog.parquet"],
            "entity_grain": "voter_aggregate",
            "source_trust": "official_or_primary",
            "parquet_bytes": i_sz,
            "parquet_sha256": i_sha,
            "parquet_md5": i_md5,
            "row_count": len(index_rows),
            "col_count": len(TABULAR_INDEX_COLUMNS),
        }
    )

    live_catalog = {
        "schema_version": "eavs_silver_catalog.v1",
        "bucket": DEFAULT_RAW_BUCKET,
        "release_ordinal": 3,
        "families": {"tabular": {"artifacts": artifacts}},
        "derived_families": {},
    }
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(live_catalog).encode("utf-8"))
    return keep_key, denied_key, idx_key


def test_empty_stage_merge_live_rebuilds_filtered_cluster_index_dry_run_and_live(
    tmp_path: Path,
) -> None:
    """Blocker 3: empty staging dir rebuilds filtered _tabular_cluster_index.parquet."""
    ro_client = _ReadOnlyMockR2Client()
    keep_key, denied_key, idx_key = _seed_live_tabular_with_exclusion(ro_client, include_keep=True)
    assert keep_key is not None

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/tx/counts.csv",
                "route": "tabular",
                "license_class": "public_domain_state",
            }
        ],
    )
    empty_stage = tmp_path / "empty_stage"
    empty_stage.mkdir()
    before_snap = _snapshot_tree(empty_stage)

    dry_out = tmp_path / "dry_out" / "silver_catalog.v1.json"
    dry_res = publish_silver_release(
        silver_v1_root=empty_stage,
        schema_catalog_path=schema_path,
        out_catalog_path=dry_out,
        client=ro_client,
        dry_run=True,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert ro_client.write_ops == []
    assert _snapshot_tree(empty_stage) == before_snap
    assert dry_res["release_ordinal"] == 4
    assert dry_res["merged_index_families"] == ["tabular"]
    assert dry_res["carried_forward_count"] == 1

    dry_cat = json.loads(dry_out.read_text(encoding="utf-8"))
    tab_arts = {a["silver_r2_key"]: a for a in dry_cat["families"]["tabular"]["artifacts"]}
    assert set(tab_arts) == {keep_key, idx_key}
    assert tab_arts[idx_key]["row_count"] == 1
    assert dry_cat["summary"]["provenance_coverage"]["coverage_pct"] == 100.0
    assert dry_cat["carry_forward_exclusions"] == [
        {
            "silver_r2_key": denied_key,
            "family": "tabular",
            "row_count": 25,
            "reason": "ring1_enclave_permanent",
        }
    ]
    lineage_doc = json.loads(
        (dry_out.parent / "silver_lineage.v1.json").read_text(encoding="utf-8")
    )
    assert set(lineage_doc["entries"]) == {keep_key, idx_key}

    # Live publish mode writes & uploads the rebuilt filtered cluster index + receipt to R2.
    rw_client = _WritableMockR2Client(ro_client.objects)
    live_stage = tmp_path / "live_stage"
    live_stage.mkdir()
    live_out = tmp_path / "live_out" / "silver_catalog.v1.json"
    live_res = publish_silver_release(
        silver_v1_root=live_stage,
        schema_catalog_path=schema_path,
        out_catalog_path=live_out,
        client=rw_client,
        dry_run=False,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert live_res["merged_index_families"] == ["tabular"]
    assert ("put_file", idx_key) in rw_client.write_ops
    assert ("put_bytes", f"{idx_key}.sha256.json") in rw_client.write_ops

    uploaded_idx = tmp_path / "uploaded_idx.parquet"
    uploaded_idx.write_bytes(rw_client.objects[idx_key])
    idx_df = pd.read_parquet(uploaded_idx)
    assert idx_df["silver_r2_key"].tolist() == [keep_key]


def test_empty_stage_merge_live_drops_cluster_index_when_entire_family_excluded(
    tmp_path: Path,
) -> None:
    """When zero carried family artifacts survive, do not emit an empty cluster index."""
    client = _ReadOnlyMockR2Client()
    _, denied_key, idx_key = _seed_live_tabular_with_exclusion(client, include_keep=False)

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/tx/counts.csv",
                "route": "tabular",
                "license_class": "public_domain_state",
            }
        ],
    )
    empty_stage = tmp_path / "empty_stage"
    empty_stage.mkdir()
    out_cat = tmp_path / "out" / "silver_catalog.v1.json"

    res = publish_silver_release(
        silver_v1_root=empty_stage,
        schema_catalog_path=schema_path,
        out_catalog_path=out_cat,
        client=client,
        dry_run=True,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert client.write_ops == []
    assert res["merged_index_families"] == []
    cat = json.loads(out_cat.read_text(encoding="utf-8"))
    assert "tabular" not in cat["families"]
    assert {e["silver_r2_key"]: e["reason"] for e in cat["carry_forward_exclusions"]} == {
        denied_key: "ring1_enclave_permanent",
        idx_key: "stale_cluster_index",
    }


def test_r1_f2_colliding_pre_normalized_key_never_drops_silver_or_clobbers_index(
    tmp_path: Path,
) -> None:
    """R1 Finding 2: colliding pre_normalized r2_keys stay namespaced from Silver artifacts."""
    client = _ReadOnlyMockR2Client()
    keep_key, denied_key, idx_key = _seed_live_tabular_with_exclusion(client, include_keep=True)
    assert keep_key is not None

    live_cat = json.loads(client.objects["manifests/silver_catalog.v1.json"].decode("utf-8"))
    live_cat["pre_normalized_parquets"] = {
        "schema_version": PRE_NORMALIZED_SCHEMA_VERSION,
        "generated_at_utc": "2026-12-30T00:00:00Z",
        "summary": {
            "admitted_count": 3,
            "admitted_rows": 30,
            "admitted_bytes": 3072,
            "excluded_count": 0,
            "excluded_by_reason": {},
        },
        "entries": [
            _pre_entry(keep_key, row_count=10),
            _pre_entry(idx_key, row_count=10),
            _pre_entry(
                "companions-cache/eavs_big_harvests/w1_ces/url_silver_consumer.parquet",
                source_urls=[f"https://dad.spicygov.ai/{denied_key}"],
                row_count=10,
            ),
        ],
    }
    client.put_raw("manifests/silver_catalog.v1.json", json.dumps(live_cat).encode("utf-8"))

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "raw/tx/counts.csv",
                "route": "tabular",
                "license_class": "public_domain_state",
            },
            {
                "r2_key": "companions-cache/eavs_big_harvests/w1_ces/url_silver_consumer.parquet",
                "license_class": "open_public_gov",
            },
        ],
    )
    empty_stage = tmp_path / "empty_stage"
    empty_stage.mkdir()
    out_cat = tmp_path / "out" / "silver_catalog.v1.json"

    res = publish_silver_release(
        silver_v1_root=empty_stage,
        schema_catalog_path=schema_path,
        out_catalog_path=out_cat,
        client=client,
        dry_run=True,
        merge_live=True,
        run_odcs_gate=False,
    )
    assert client.write_ops == []
    assert res["merged_index_families"] == ["tabular"]
    assert res["carried_forward_count"] == 1

    cat = json.loads(out_cat.read_text(encoding="utf-8"))
    tab_arts = {a["silver_r2_key"]: a for a in cat["families"]["tabular"]["artifacts"]}
    # Valid carried keep_key AND rebuilt cluster index MUST survive!
    assert set(tab_arts) == {keep_key, idx_key}
    assert tab_arts[idx_key]["row_count"] == 1

    silver_excls = {
        e["silver_r2_key"]: e["reason"]
        for e in cat["carry_forward_exclusions"]
        if "silver_r2_key" in e
    }
    pre_excls = {e["r2_key"]: e["reason"] for e in cat["carry_forward_exclusions"] if "r2_key" in e}
    assert silver_excls == {denied_key: "ring1_enclave_permanent"}
    assert pre_excls == {
        keep_key: "invalid_pre_normalized_prefix",
        idx_key: "invalid_pre_normalized_prefix",
        "companions-cache/eavs_big_harvests/w1_ces/url_silver_consumer.parquet": (
            "excluded_upstream_silver_input"
        ),
    }
