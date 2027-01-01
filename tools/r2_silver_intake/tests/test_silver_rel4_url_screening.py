"""Regression tests for R2 URL-screening hardening in Silver Release 4 carry-forward."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from test_silver_rel4_carry_forward import _pre_entry, _write_schema

from r2_silver_intake.cli._release_clearance import (
    carry_forward_denial,
    is_r2_storage_key,
    pre_normalized_entry_denial,
)
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    public_raw_denial,
    referenced_keys_with_origin,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    extract_raw_subpaths,
    inspect_non_bucket_url,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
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


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        # R5 Blocker 1: whitespace after / (%20, %09, NBSP) before r2://, s3://, file://
        ("https://example.org/%20r2://other-bucket/unreviewed_root.csv", "unreviewed_license"),
        ("https://example.org/%20s3://other-bucket/unreviewed_root.csv", "unreviewed_license"),
        ("https://example.org/%09r2://dad-spicygov-raw/catalog_private.csv", "restricted_license"),
        ("https://example.org/\u00a0r2://d6_voter_panel/report.csv", "ring1_enclave_permanent"),
        ("https://example.org/%20file:///etc/passwd", "quarantine_unreviewed"),
        (
            "https://example.org/fetch/%20r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://example.org/fetch/%20file:///etc/passwd", "quarantine_unreviewed"),
        (
            "https://proxy.example/fetch?src=/%20r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://proxy.example/fetch#src=/%20file:///etc/passwd", "quarantine_unreviewed"),
    ],
)
def test_r5_whitespace_after_slash_embedded_uris_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """R5 Blocker 1: whitespace between / and scheme cannot bypass embedded URI or scheme gates."""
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


@pytest.mark.parametrize(
    ("bad_ref", "expected_pre_reason", "expected_carry_reason"),
    [
        # R5 Blocker 2: embedded file://, r2://, s3:// in non-URL raw_r2_keys / remap / full
        (
            "a/b/../../r2://d6_voter_panel/report.csv",
            "ring1_enclave_permanent",
            "ring1_enclave_permanent",
        ),
        (
            "a/b/../../s3://d6_voter_panel/report.csv",
            "ring1_enclave_permanent",
            "ring1_enclave_permanent",
        ),
        (
            "prefix/r2://dad-spicygov-raw/catalog_private.csv",
            "restricted_license",
            "restricted_license",
        ),
        (
            "prefix/s3://other-bucket/catalog_private.csv",
            "restricted_license",
            "restricted_license",
        ),
        ("prefix/r2://other-bucket/unreviewed_root.csv", "unreviewed_license", None),
        (
            "bare.zip::./r2://dad-spicygov-raw/catalog_private.csv",
            "restricted_license",
            "restricted_license",
        ),
        (
            "bare.zip::/%20r2://dad-spicygov-raw/catalog_private.csv",
            "restricted_license",
            "restricted_license",
        ),
        ("bare.zip::./r2://other-bucket/unreviewed_root.csv", "unreviewed_license", None),
        ("bare.zip::/%20s3://other-bucket/unreviewed_root.csv", "unreviewed_license", None),
        ("bare.zip::prefix/file:///etc/passwd", "quarantine_unreviewed", "quarantine_unreviewed"),
        ("a/b/../../file:///etc/passwd", "quarantine_unreviewed", "quarantine_unreviewed"),
        ("./file:///etc/passwd", "quarantine_unreviewed", "quarantine_unreviewed"),
        ("/./file:///etc/passwd", "quarantine_unreviewed", "quarantine_unreviewed"),
        ("/%20file:///etc/passwd", "quarantine_unreviewed", "quarantine_unreviewed"),
    ],
)
def test_r5_non_url_embedded_bucket_and_file_uris_fail_closed_everywhere(
    tmp_path: Path,
    bad_ref: str,
    expected_pre_reason: str,
    expected_carry_reason: str | None,
) -> None:
    """R5 Blocker 2: embedded r2://, s3://, and file:// fail closed across all clearance paths."""
    key = "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet"
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": key, "license_class": "open_public_gov"},
            {"r2_key": "catalog_private.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))

    # 1. pre_normalized_entry_denial via raw_r2_keys
    entry = _pre_entry(
        key,
        license_class="open_public_gov",
        raw_r2_keys=[bad_ref],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == expected_pre_reason

    # 2. carry_forward_denial via raw_r2_keys, remapped_from_r2_key, and raw_r2_keys_full
    if expected_carry_reason is not None:
        assert public_raw_denial(bad_ref, source_catalog=lookup) == expected_carry_reason
        assert (
            carry_forward_denial({"raw_r2_keys": [bad_ref]}, None, None, source_catalog=lookup)
            == expected_carry_reason
        )
        assert (
            carry_forward_denial(
                {"raw_r2_keys": ["raw/tx/counts.csv"], "remapped_from_r2_key": bad_ref},
                None,
                None,
                source_catalog=lookup,
            )
            == expected_carry_reason
        )
        assert (
            carry_forward_denial(
                {"raw_r2_keys": ["raw/tx/counts.csv"]},
                None,
                {
                    "original_entry": {"raw_r2_keys": ["raw/tx/counts.csv"]},
                    "receipt_evidence": None,
                    "raw_r2_keys_full": ["raw/tx/counts.csv", bad_ref],
                    "receipt_bound": True,
                },
                source_catalog=lookup,
            )
            == expected_carry_reason
        )


def test_r5_legitimate_bucket_uri_produces_no_duplicate_keys() -> None:
    """Legitimate r2://bucket/key canonicalizes cleanly without duplicating keys."""
    assert canonical_source_key("r2://dad-spicygov-raw/raw/tx/counts.csv") == "raw/tx/counts.csv"
    assert canonical_source_key("./r2://dad-spicygov-raw/raw/tx/counts.csv") == "raw/tx/counts.csv"
    assert referenced_keys_with_origin(
        {"raw_r2_keys": ["r2://dad-spicygov-raw/raw/tx/counts.csv"]}
    ) == {"raw/tx/counts.csv": True}


def test_r6_b1_semicolon_joined_remapped_from_r2_key_screens_every_segment(
    tmp_path: Path,
) -> None:
    """R6 Blocker 1: '; '-joined multi-key remapped_from_r2_key screens every segment."""
    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {"r2_key": "raw/tx/counts.csv", "license_class": "public_domain_state"},
            {"r2_key": "raw/tx/other.csv", "license_class": "public_domain_state"},
            {"r2_key": "catalog_private.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))

    # Clean multi-key remap passes and does not break truncated-receipt verification.
    upstream_ok: set[str] = set()
    assert (
        carry_forward_denial(
            {
                "raw_r2_keys": ["raw/tx/counts.csv", "raw/tx/other.csv"],
                "remapped_from_r2_key": "raw/tx/counts.csv; raw/tx/other.csv",
            },
            None,
            None,
            source_catalog=lookup,
            upstream=upstream_ok,
        )
        is None
    )

    # Ring-1 or restricted second segment fails closed.
    assert (
        carry_forward_denial(
            {
                "raw_r2_keys": ["raw/tx/counts.csv"],
                "remapped_from_r2_key": (
                    "raw/tx/counts.csv; raw/fetched-tier-bc/pa_voter_file/r.csv"
                ),
            },
            None,
            None,
            source_catalog=lookup,
        )
        == "ring1_enclave_permanent"
    )
    assert (
        carry_forward_denial(
            {
                "raw_r2_keys": ["raw/tx/counts.csv"],
                "remapped_from_r2_key": (
                    "raw/tx/counts.csv; prefix/r2://dad-spicygov-raw/catalog_private.csv"
                ),
            },
            None,
            None,
            source_catalog=lookup,
        )
        == "restricted_license"
    )
    # Blank segment after semicolon fails closed.
    assert (
        carry_forward_denial(
            {
                "raw_r2_keys": ["raw/tx/counts.csv"],
                "remapped_from_r2_key": "raw/tx/counts.csv; ",
            },
            None,
            None,
            source_catalog=lookup,
        )
        == "quarantine_unreviewed"
    )
    # Transitive silver/v1/ reference inside second remap segment is tracked in upstream.
    upstream_silver: set[str] = set()
    assert (
        carry_forward_denial(
            {
                "raw_r2_keys": ["raw/tx/counts.csv"],
                "remapped_from_r2_key": (
                    "raw/tx/counts.csv; silver/v1/tabular/upstream_bad.parquet"
                ),
            },
            None,
            None,
            source_catalog=lookup,
            upstream=upstream_silver,
        )
        is None
    )
    assert upstream_silver == {"silver/v1/tabular/upstream_bad.parquet"}


def test_r6_b2_backslash_archive_delimiter_normalized_before_split(tmp_path: Path) -> None:
    """R6 Blocker 2: '!\\' archive delimiters split identically to '!/' and reject escapes."""
    assert canonical_source_key(r"bare.zip!\catalog_private.csv") == "bare.zip::catalog_private.csv"
    with pytest.raises(InvalidSourceKey):
        canonical_source_key(r"bare.zip!\..\raw\tx\counts.csv")

    schema_path = _write_schema(
        tmp_path / "schema_catalog.parquet",
        [
            {
                "r2_key": "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet",
                "license_class": "open_public_gov",
            },
            {"r2_key": "catalog_private.csv", "license_class": PRIVATE_RESTRICTED_LICENSE},
        ],
    )
    lookup = catalog_by_key(pd.read_parquet(schema_path).to_dict("records"))
    entry = _pre_entry(
        "companions-cache/eavs_big_harvests/w1_ces/ces_cumulative.parquet",
        license_class="open_public_gov",
        raw_r2_keys=[r"bare.zip!\catalog_private.csv"],
    )
    assert pre_normalized_entry_denial(entry, schema_lookup=lookup) == "restricted_license"
    assert public_raw_denial(r"bare.zip!\..\raw\tx\counts.csv", source_catalog=lookup) == (
        "quarantine_unreviewed"
    )


@pytest.mark.parametrize(
    ("bad_url", "expected_reason"),
    [
        # R6 Blocker 3: ';' query/fragment separators & RFC 3986 scheme boundaries
        ("https://proxy.example/fetch?a=1;key=catalog_private.csv", "restricted_license"),
        ("https://proxy.example/fetch?x=1&a=2;key=catalog_private.csv", "restricted_license"),
        ("https://proxy.example/fetch#a=1;src=file:///etc/passwd", "quarantine_unreviewed"),
        ("https://proxy.example/fetch#a=1;catalog_private.csv", "restricted_license"),
        (
            "https://proxy.example/fetch?x=a:r2://other-bucket/unreviewed_root.csv",
            "unreviewed_license",
        ),
        ("https://proxy.example/fetch?x=a:file:///etc/passwd", "quarantine_unreviewed"),
    ],
)
def test_r6_b3_semicolon_params_and_rfc3986_scheme_boundaries_fail_closed(
    tmp_path: Path, bad_url: str, expected_reason: str
) -> None:
    """R6 Blocker 3: ';' delimited params and RFC 3986 scheme boundaries fail closed."""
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


def test_r6_raw_disposition_screens_embedded_bucket_uris() -> None:
    """R6 alignment: classify_raw_object_disposition blocks embedded Ring-1 bucket URIs."""
    disp = classify_raw_object_disposition("a/b/../../r2://d6_voter_panel/report.csv")
    assert disp.disposition == "ring1_enclave_permanent"
    assert disp.allow_public_silver is False


@pytest.mark.parametrize(
    ("remap_val", "expected_reason"),
    [
        ("raw/tx/counts.csv%3braw/fetched-tier-bc/pa_voter_file/r.csv", "ring1_enclave_permanent"),
        (
            "raw/tx/counts.csv\uff1braw/fetched-tier-bc/pa_voter_file/r.csv",
            "ring1_enclave_permanent",
        ),
        ("https://example.org/a?x=1;y=2", "quarantine_unreviewed"),
        ("https://example.org/clean.csv", "quarantine_unreviewed"),
    ],
)
def test_r7_remapped_from_r2_key_decodes_semicolon_and_rejects_urls(
    remap_val: str, expected_reason: str
) -> None:
    """R7: remapped_from_r2_key decodes %3b / fullwidth semicolon and rejects non-bucket URLs."""
    assert (
        carry_forward_denial(
            {"raw_r2_keys": ["raw/tx/counts.csv"], "remapped_from_r2_key": remap_val},
            None,
            None,
            source_catalog=None,
        )
        == expected_reason
    )


@pytest.mark.parametrize(
    ("malformed_key", "expected_disposition"),
    [
        ("a/b/r2://", "quarantine_unreviewed"),
        ("a/b/r2://bucket/../../escape.csv", "quarantine_unreviewed"),
        ("a/b/r2://silver_private/x.parquet", "ring1_enclave_permanent"),
        ("a/b/s3://d6_voter_panel/../../safe.csv", "quarantine_unreviewed"),
    ],
)
def test_r7_raw_disposition_handles_malformed_embedded_bucket_uris_fail_closed(
    malformed_key: str, expected_disposition: str
) -> None:
    """R7: malformed/escaping embedded bucket URIs return fail-closed disposition without crash."""
    disp = classify_raw_object_disposition(malformed_key)
    assert disp.disposition == expected_disposition
    assert disp.allow_public_silver is False
