"""Regression tests for R2 URL-screening hardening in Silver Release 4 carry-forward."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from test_silver_rel4_carry_forward import _pre_entry, _write_schema

from r2_silver_intake.cli._release_clearance import is_r2_storage_key, pre_normalized_entry_denial
from r2_silver_intake.cli._ring0_clearance import catalog_by_key
from r2_silver_intake.cli._source_keys import inspect_non_bucket_url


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
