"""Regression tests for R2 URL-screening hardening in Silver Release 4 carry-forward."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from test_silver_rel4_carry_forward import _pre_entry, _write_schema

from r2_silver_intake.cli._release_clearance import is_r2_storage_key, pre_normalized_entry_denial
from r2_silver_intake.cli._ring0_clearance import catalog_by_key
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    extract_raw_subpaths,
    inspect_non_bucket_url,
)
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        # R2 Blocker 1: archive-member :: / !/ inside non-bucket URLs
        ("https://example.org/bare_outer.zip::catalog_unreviewed.csv", "unreviewed_license"),
        ("https://example.org/bare_outer.zip::catalog_sage.csv", "unreviewed_license"),
        ("https://example.org/bare_outer.zip!/catalog_unreviewed.csv", "unreviewed_license"),
        (
            "https://proxy.example/fetch?key=dir/bare_outer.zip::catalog_unreviewed.csv",
            "unreviewed_license",
        ),
        # R2 Blocker 2: embedded /raw/ smuggling & R2/S3 path-style bucket URLs
        (
            "https://proxy.example/a/raw/unreviewed/foo.csv?key=raw/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/a/raw/unreviewed/foo.csv"
            "?src=https://cdn.example/raw/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        (
            "https://github.com/org/repo/raw/main/file.csv?key=raw/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        (
            "https://github.com/org/repo/raw/main/file.csv"
            "?src=https://cdn.example/raw/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        (
            "https://acc.r2.cloudflarestorage.com/dad-spicygov-raw/raw/unreviewed/bar.csv",
            "unreviewed_license",
        ),
        (
            "https://example.org/dad-spicygov-raw/raw/unreviewed/bar.csv",
            "unreviewed_license",
        ),
        # R2 Blocker 3: r2:// and s3:// URIs inside URL query / fragment
        (
            "https://proxy.example/fetch?src=r2://dad-spicygov-raw/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch?src=s3://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch#r2://dad-spicygov-raw/unreviewed_root.csv",
            "unreviewed_license",
        ),
    ],
)
def test_r2_url_archive_smuggling_bucket_and_query_uri_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """All R2 Blocker 1-3 URL smuggling vectors must fail closed."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "catalog_unreviewed.csv", "license_class": None},
            {"r2_key": "catalog_sage.csv", "license_class": "academic_public_sage"},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["cumulative_2006-2025.feather"],
        source_urls=[bad_url],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == expected_reason


@pytest.mark.parametrize(
    "clean_url",
    [
        "https://github.com/org/repo/raw/main/file.csv",
        "https://raw.githubusercontent.com/org/repo/main/file.csv",
        "https://gitlab.com/org/repo/-/raw/main/file.csv",
        "https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/TEST",
        "https://web.archive.org/web/20240101/https://example.org/data.csv",
    ],
)
def test_r2_legitimate_code_host_and_public_urls_remain_allowed(
    tmp_path: Path, clean_url: str
) -> None:
    """Known code-hosting raw file URLs remain allowed when absent from schema_catalog."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [{"r2_key": key, "license_class": "open_public_gov"}],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    entry: dict[str, Any] = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["openelections-data-ky/2020/20201103__ky__general__precinct.csv"],
        source_urls=[clean_url],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) is None


def test_r2_parsed_url_tracks_non_path_and_bucket_uri_candidates() -> None:
    """ParsedSourceUrl records bucket_uri_candidates and non_path_candidates separately."""
    info = inspect_non_bucket_url(
        "https://proxy.example/fetch?src=r2://dad-spicygov-raw/unreviewed_root.csv"
    )
    assert info is not None
    assert "unreviewed_root.csv" in info.non_path_candidates
    assert "unreviewed_root.csv" in info.bucket_uri_candidates
    assert is_r2_storage_key("dad-spicygov-raw/raw/unreviewed/bar.csv") is True


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        # R3 Blocker 1: query/fragment :: without / & bare catalog keys
        (
            "https://proxy.example/fetch?key=bare_outer.zip::catalog_unreviewed.csv",
            "unreviewed_license",
        ),
        ("https://proxy.example/fetch?key=bare_outer.zip::catalog_sage.csv", "unreviewed_license"),
        (
            "https://proxy.example/fetch#bare_outer.zip::catalog_unreviewed.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch?key=bare_outer.zip::catalog_quarantined.csv",
            "quarantine_unreviewed",
        ),
        (
            "https://proxy.example/fetch?key=bare_outer.zip::catalog_private.csv",
            "restricted_license",
        ),
        ("https://proxy.example/fetch?key=catalog_private.csv", "restricted_license"),
        ("https://proxy.example/fetch#catalog_private.csv", "restricted_license"),
        # R3 Blocker 2: r2:///s3:// inside URL path & fragment k=v / file://
        (
            "https://example.org/bare_outer.zip::r2://dad-spicygov-raw/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://example.org/bare_outer.zip!/r2://dad-spicygov-raw/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://example.org/bare_outer.zip::s3://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch"
            "?src=https://cdn.example/bare_outer.zip::r2://dad-spicygov-raw/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://example.org/r2://other-bucket/unreviewed_root.csv", "unreviewed_license"),
        ("https://example.org/s3://other-bucket/unreviewed_root.csv", "unreviewed_license"),
        (
            "https://proxy.example/fetch#src=r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch#src=s3://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://proxy.example/fetch#src=file:///etc/passwd", "quarantine_unreviewed"),
        # R3 Blocker 3: code-host archive delimiters & nested /raw/ suffixes
        (
            "https://github.com/org/repo/raw/main/bare.zip::a/raw/unreviewed/foo.csv",
            "unreviewed_license",
        ),
        (
            "https://github.com/org/repo/raw/main/bare.zip::a/raw/private/secret.csv",
            "restricted_license",
        ),
        (
            "https://github.com/org/repo/raw/main/bare.zip!/a/raw/private/secret.csv",
            "restricted_license",
        ),
        ("https://github.com/org/repo/raw/main/foo/raw/private/secret.csv", "restricted_license"),
    ],
)
def test_r3_url_query_bare_path_bucket_fragment_and_nested_raw_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """All R3 Blocker 1-3 URL vectors fail closed while preserving clean code-host URLs."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "catalog_unreviewed.csv", "license_class": None},
            {"r2_key": "catalog_sage.csv", "license_class": "academic_public_sage"},
            {
                "r2_key": "catalog_quarantined.csv",
                "license_class": "open_public_gov",
                "quarantine_reason": "pending review",
            },
            {"r2_key": "catalog_private.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
            {"r2_key": "raw/private/secret.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["cumulative_2006-2025.feather"],
        source_urls=[bad_url],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == expected_reason


def test_r3_extract_raw_subpaths_finds_all_nested_and_archive_raw_suffixes() -> None:
    assert extract_raw_subpaths("org/repo/raw/main/foo/raw/private/secret.csv") == (
        "raw/main/foo/raw/private/secret.csv",
        "raw/private/secret.csv",
    )
    assert extract_raw_subpaths("org/repo/raw/main/bare.zip::a/raw/private/secret.csv") == (
        "raw/main/bare.zip",
        "raw/private/secret.csv",
    )


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        # R4 Blocker A: leading-slash scheme parity in canonical_source_key
        ("https://example.org/r2://d6_voter_panel/report.csv", "ring1_enclave_permanent"),
        ("https://example.org/r2://dad-spicygov-raw/catalog_private.csv", "restricted_license"),
        ("https://example.org/file:///etc/passwd", "quarantine_unreviewed"),
        (
            "https://example.org/bare.zip::/r2://dad-spicygov-raw/catalog_private.csv",
            "restricted_license",
        ),
        ("https://example.org/bare.zip::/file:///etc/passwd", "quarantine_unreviewed"),
        ("https://proxy.example/fetch?src=/file:///etc/passwd", "quarantine_unreviewed"),
        ("https://proxy.example/fetch#src=/file:///etc/passwd", "quarantine_unreviewed"),
        # R4 Blocker B: embedded /r2://, /s3://, /file:// at any / segment boundary
        (
            "https://proxy.example/fetch/r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch/s3://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch/r2://other-bucket/catalog_private.csv",
            "restricted_license",
        ),
        (
            "https://proxy.example/fetch/r2://dad-spicygov-raw/catalog_private.csv",
            "restricted_license",
        ),
        (
            "https://github.com/org/repo/raw/main/r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch?src=prefix/r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        (
            "https://proxy.example/fetch#src=prefix/r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://example.org/fetch/file:///etc/passwd", "quarantine_unreviewed"),
    ],
)
def test_r4_leading_slash_and_embedded_bucket_or_file_uris_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """All R4 Blocker A & B leading-slash and embedded URI vectors fail closed."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "catalog_private.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=["cumulative_2006-2025.feather"],
        source_urls=[bad_url],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == expected_reason


def test_r4_canonical_source_key_leading_slash_parity() -> None:
    """Leading slashes cannot bypass bucket stripping or non-bucket scheme rejection."""
    assert canonical_source_key("/r2://d6_voter_panel/report.csv") == "d6_voter_panel/report.csv"
    assert canonical_source_key("/r2://dad-spicygov-raw/catalog_private.csv") == (
        "catalog_private.csv"
    )
    assert canonical_source_key("bare.zip::/r2://dad-spicygov-raw/catalog_private.csv") == (
        "bare.zip::catalog_private.csv"
    )
    with pytest.raises(InvalidSourceKey):
        canonical_source_key("/file:///etc/passwd")
    with pytest.raises(InvalidSourceKey):
        canonical_source_key("bare.zip::/file:///etc/passwd")
