"""Hardening regression tests for Ring-0 URL, NFKC, traversal, and archive OCR gates (R3-R5)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from test_public_source_aliases import CLEAN, HELD, LOCKED, RING1, _merge, _row, _silver

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_lineage import _extract_lineage_provenance
from r2_silver_intake.cli._h1_pre_normalized import _evaluate_one_pre_normalized
from r2_silver_intake.cli._h1_sources import (
    _extract_r2_key_from_url,
    _sanitize_public_excluded_fields,
)
from r2_silver_intake.cli._pdf_ocr_selection import public_ocr_denials, select_ocr_candidates
from r2_silver_intake.cli._release_clearance import carry_forward_denial, incomplete_keys
from r2_silver_intake.cli._release_common import PRE_NORMALIZED_SCHEMA_VERSION
from r2_silver_intake.cli._release_provenance import _validate_pre_normalized_payload
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    promotion_block,
    public_denial,
    public_raw_denial,
    referenced_urls,
)
from r2_silver_intake.cli._runner_common import adapter_parser_version
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    inspect_non_bucket_url,
    is_silver_namespace_key,
    source_id,
)
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import (
    _materialize_parent_object,
    run_archive_pdfs_ocr,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
from r2_silver_intake.intake.adapters.pdf_ocr import OCR_EXTRACTOR_TOOL
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
)
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES


def _pre_norm_doc(entry_overrides: dict[str, Any]) -> dict[str, Any]:
    base_entry: dict[str, Any] = {
        "r2_key": (
            "companions-cache/eavs_big_harvests/w5/nc_voter_roll_county_demo_agg_public_k11.parquet"
        ),
        "source_group": "w5",
        "license_class": "public_domain_state",
        "adapter_id": "pre_normalized_parquet",
        "parser_version": "pre_normalized.v1",
        "source_urls": ["https://eac.gov/eavs/2024.csv"],
        "raw_r2_keys": ["raw/fetched-tier-bc/nc_sbe/ncvoter_statewide.zip"],
        "row_count": 100,
        "col_count": 3,
        "columns": ["county", "year", "voter_count"],
        "parquet_bytes": 4096,
        "parquet_sha256": "a" * 64,
        "parquet_md5": "a" * 32,
        "disclosure_k_min_verified": 11,
    }
    base_entry.update(entry_overrides)
    return {"schema_version": PRE_NORMALIZED_SCHEMA_VERSION, "entries": [base_entry]}


def test_b1_pre_normalized_payload_allows_k11_summary_but_blocks_bad_sources() -> None:
    validated = _validate_pre_normalized_payload(_pre_norm_doc({}))
    assert validated["summary"]["admitted_count"] == 1

    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(_pre_norm_doc({"raw_r2_keys": ["raw/tx/poll_book.csv"]}))

    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(
            _pre_norm_doc(
                {"r2_key": "companions-cache/eavs_big_harvests/w5/ny_socrata_filers.parquet"}
            )
        )

    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(
            _pre_norm_doc(
                {"r2_key": "raw/fetched-tier-bc/d6_voter_panel/summary_public_k11.parquet"}
            )
        )

    with pytest.raises(ValueError, match="silver_private|clearance"):
        _validate_pre_normalized_payload(_pre_norm_doc({"r2_key": "silver\uff3fprivate/a.parquet"}))
    with pytest.raises(ValueError, match="silver_private|clearance"):
        _validate_pre_normalized_payload(
            _pre_norm_doc({"source_urls": ["https://example.org/silver%5Fprivate/v1/a.parquet"]})
        )


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "https%3A%2F%2Fexample.com/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "gs://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "ftp://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
    ],
)
def test_b2_non_bucket_and_encoded_scheme_urls_never_fail_open(bad_url: str) -> None:
    assert classify_raw_object_disposition(bad_url).disposition == RING1
    assert public_raw_denial(bad_url) == RING1
    assert public_denial(bad_url) == RING1
    assert promotion_block(bad_url, {"license_class": "public_domain_state"}) == RING1
    assert public_ocr_denials([_row(bad_url)]) == {bad_url: RING1}
    assert carry_forward_denial(
        {"raw_r2_keys": [], "source_urls": [bad_url]}, None, None, source_catalog=None
    )


def test_b2_url_catalog_holds_and_ocr_reject_non_bucket_urls() -> None:
    held_catalog = catalog_by_key([{"r2_key": CLEAN, "allow_public_silver": False}])
    for url in (
        f"https://example.com/{CLEAN}",
        f"https%3A%2F%2Fexample.com/{CLEAN}",
        f"https://example.com/dad-raw/{CLEAN}",
    ):
        assert public_raw_denial(url, source_catalog=held_catalog) == HELD
        assert public_ocr_denials([_row(url)], source_catalog=held_catalog) == {url: HELD}
    clean_url = "https://example.org/county/counts.pdf"
    assert public_ocr_denials([_row(clean_url)]) == {clean_url: HELD}


@pytest.mark.parametrize(
    "record",
    [
        {"raw_r2_keys": [CLEAN], "source_url": "https://example.org/pa/2024_Deficiency_List.pdf"},
        {"raw_r2_keys": [CLEAN], "url": "https://example.org/pa/2024_Deficiency_List.pdf"},
        {
            "raw_r2_keys": [CLEAN],
            "raw_sha256": {"https://example.org/pa/2024_Deficiency_List.pdf": "a" * 64},
        },
        {
            "raw_r2_keys": [CLEAN],
            "raw_input_sha256": {
                "https%3A%2F%2Fexample.org/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf": "a"
                * 64
            },
        },
    ],
)
def test_b3_urls_in_sha_maps_and_singular_url_fields_are_screened(record: dict[str, Any]) -> None:
    assert referenced_urls(record)
    assert carry_forward_denial(record, None, None, source_catalog=None)
    assert public_denial(CLEAN, record)


@pytest.mark.parametrize(
    "key",
    [
        "raw/fetched-tier-bc/tier1_pa/mail_ballots/",
        "raw/fetched-tier-bc/tier1_pa/mail_ballots",
        "raw/public/outer.zip!/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "s3://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        r"r2://fetched-tier-bc\tier1_pa\mail_ballots\x.pdf",
        "s3://pa_voter_file/report.csv",
        "gs://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "ftp://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "tier1_pa/mail_ballots/x.pdf",
        "browser_harvest/ga_absentee/roll.csv",
        "https://example.com/dad-raw/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "https://example.com/download?key=raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
    ],
)
def test_b4_ring1_dir_bang_bucket_mount_and_query_vectors_blocked(key: str) -> None:
    assert classify_raw_object_disposition(key).disposition == RING1
    assert public_raw_denial(key) == RING1
    assert public_denial(key) == RING1


def test_b4_bang_archive_catalog_hold_and_query_catalog_hold() -> None:
    catalog = catalog_by_key(
        [
            {"r2_key": "raw/tx/secret.zip", "allow_public_silver": False},
            {"r2_key": CLEAN, "allow_public_silver": False},
        ]
    )
    assert public_raw_denial("raw/tx/secret.zip!/doc.pdf", source_catalog=catalog) == HELD
    assert (
        public_raw_denial(
            f"https://example.com/download?key={CLEAN}",
            source_catalog=catalog,
        )
        == HELD
    )


def test_b4_transitive_silver_exclusion_from_bucket_https_and_gs_urls() -> None:
    result = _merge(
        {
            "https_consumer": {"source_urls": [f"https://example.org/bucket/{_silver('bad')}"]},
            "gs_consumer": {"source_urls": [f"gs://{_silver('bad')}"]},
            "bad": {"raw_r2_keys": [LOCKED]},
            "safe": {},
        }
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe")}
    assert result.exclusions[_silver("bad")]["reason"] == RING1
    assert (
        result.exclusions[_silver("https_consumer")]["reason"] == "excluded_upstream_silver_input"
    )
    assert result.exclusions[_silver("gs_consumer")]["reason"] == "excluded_upstream_silver_input"


@pytest.mark.parametrize(
    "evasion",
    [
        "silver%" + "25" * 16 + "5Fprivate/v1/input.parquet",
        "silver\uff3fprivate/v1/input.parquet",
        "\uff53\uff49\uff4c\uff56\uff45\uff52\uff3f\uff50\uff52\uff49\uff56\uff41\uff54\uff45/v1/a.parquet",
        "silver%ef%bc%bfprivate/v1/input.parquet",
        "s\u0130lver_private/v1/input.parquet",
        "silver_private_copy/v1/input.parquet",
        "outer.zip!silver_private/a.pdf",
    ],
)
def test_b5_silver_private_nfkc_deep_encoding_and_substring_evasions_caught(
    evasion: str,
) -> None:
    assert _contains_silver_private(evasion)
    assert not classify_raw_object_disposition(evasion).allow_public_silver
    assert public_raw_denial(evasion)
    assert public_denial(evasion)
    assert carry_forward_denial({"raw_r2_keys": [evasion]}, None, None, source_catalog=None)
    assert _extract_r2_key_from_url(f"r2://bucket/{evasion}") is None
    lin = _extract_lineage_provenance(
        {
            "dataset_key": "ds",
            "record": {
                "raw_sources": [evasion, {"r2_key": evasion}],
                "source_urls": [f"r2://bucket/{evasion}"],
            },
        },
        bucket="bucket",
    )
    assert not lin["raw_r2_keys"]
    assert not lin["source_urls"]


@pytest.mark.parametrize(
    "traversal",
    [
        "raw/tx/voter_roll/../public/foo.csv",
        "raw/tx/nc_provisional/../public/foo.csv",
        "raw/tx/silver_private_copy/../public/foo.csv",
        "./silver\uff3fprivate/../raw/tx/counts.pdf",
        "./s\u0130lver_private/../raw/tx/counts.pdf",
    ],
)
def test_b5_traversal_through_hard_blocked_or_nfkc_private_fails_closed(traversal: str) -> None:
    with pytest.raises(InvalidSourceKey):
        canonical_source_key(traversal)
    assert not classify_raw_object_disposition(traversal).allow_public_silver
    assert public_raw_denial(traversal)
    assert public_denial(traversal)


def test_s1_to_s5_secondary_hardening(tmp_path: Path) -> None:
    bad_count_art = {"raw_r2_keys": [CLEAN], "raw_r2_key_count": "not-an-int"}
    assert incomplete_keys(bad_count_art)
    assert incomplete_keys({"raw_r2_keys": [CLEAN], "raw_r2_key_count": True})
    assert (
        carry_forward_denial(bad_count_art, None, None, source_catalog=None)
        == "raw_r2_keys_truncated"
    )

    class _FakeDownloadClient:
        def download_to_file(self, key: str, dest: Path) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"zip-bytes")

    dest = tmp_path / "bad.zip"
    out = _materialize_parent_object(
        "raw/tx/bad%zz.zip",
        dest_path=dest,
        client=_FakeDownloadClient(),  # type: ignore[arg-type]
        chunk_parts_map={},
        eavs_data_dir=None,
        corpora_root=None,
    )
    assert out == dest and dest.read_bytes() == b"zip-bytes"

    cands, skipped = select_ocr_candidates(
        pd.DataFrame([_row("RAW/tx/counts.pdf")]),
        source_catalog={},
        allow_empty_catalog=True,
        extra_quarantine={CLEAN: "manual_hold"},
    )
    assert not cands
    assert skipped == [{"r2_key": "RAW/tx/counts.pdf", "reason": "manual_hold"}]

    for file_url in ("file://localhost/etc/passwd", "file:///etc/passwd"):
        assert classify_raw_object_disposition(file_url).disposition == HELD
        assert public_denial(file_url) == HELD
        assert public_raw_denial(file_url) == HELD
        assert (
            carry_forward_denial(
                {"raw_r2_keys": [], "source_urls": [file_url]},
                None,
                None,
                source_catalog=None,
            )
            == HELD
        )

    for rind_key in (
        "fetched-tier-bc/tier9_tarrant_2024g_ballots/ballots_01.zip",
        "tier9_tarrant_2024g_ballots/ballots_01.zip.part001",
        "fetched-tier-bc/openstates_pgdump/2024.dump",
        "openstates_pgdump/2024.dump",
        "census/ppmf20_1_per.csv.gz",
    ):
        disp = classify_raw_object_disposition(rind_key)
        assert disp.disposition == "permanent_rind_skip"
        assert not disp.allow_public_silver


def test_r4_b1_mixed_ascii_and_fullwidth_percent_silver_private_caught() -> None:
    mixed = "100% legit/silver\uff055fprivate/v1/a.parquet"
    assert _contains_silver_private(mixed)
    assert not classify_raw_object_disposition(mixed).allow_public_silver
    assert public_denial(mixed) == RING1
    assert carry_forward_denial({"raw_r2_keys": [mixed]}, None, None, source_catalog=None)
    scrubbed = _sanitize_public_excluded_fields(
        {
            "excluded_input_sha256": {mixed: "a" * 64, CLEAN: "b" * 64},
            "excluded_input_reasons": {CLEAN: f"blocked: {mixed}"},
        }
    )
    assert mixed not in scrubbed.get("excluded_input_sha256", {})
    assert CLEAN in scrubbed.get("excluded_input_sha256", {})
    assert "excluded_input_reasons" not in scrubbed


def test_r4_b2_archive_ocr_quarantine_and_manual_gates_are_case_insensitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr.resolve_ocr_engine",
        lambda *_a, **_kw: ("tesseract", "tesseract"),
    )
    monkeypatch.setattr(
        "r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr.assert_disk_headroom",
        lambda *_a, **_kw: None,
    )
    manual_gate_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))
    upper_extra = "RAW/tx/counts.pdf"
    upper_gate = f"{manual_gate_key.upper()}::scan.pdf"
    df = pd.DataFrame([_row(upper_extra), _row(upper_gate)])
    res = run_archive_pdfs_ocr(
        df,
        out_dir=tmp_path / "ocr_out",
        summary_filename="sum.parquet",
        tables_filename="tbl.parquet",
        client=None,
        allow_empty_catalog=True,
        extra_quarantine={CLEAN: "manual_hold"},
        resume=False,
        private_enclave=False,
    )
    assert res["summary"]["parents_processed"] == 0
    assert res["skipped_reasons"] == {"audit_quarantine": 1, "manual_review_gate": 1}


@pytest.mark.parametrize(
    "aliased_silver",
    [
        "SILVER/V1/tabular/foo.parquet",
        "/silver/v1/tabular/foo.parquet",
        "silver%2Fv1/tabular/foo.parquet",
        "r2://dad-spicygov-raw/silver/v1/tabular/foo.parquet",
        "r2://s\u0130lver/v1/tabular/foo.parquet",
    ],
)
def test_r4_b3_silver_namespace_aliases_rejected_and_turkish_bucket_preserved(
    aliased_silver: str,
) -> None:
    with pytest.raises(ValueError, match="silver/v1/|silver_private"):
        _validate_pre_normalized_payload(_pre_norm_doc({"r2_key": aliased_silver}))

    pre_res = _evaluate_one_pre_normalized(
        record={
            "r2_key": aliased_silver,
            "source_group": "tabular",
            "license_class": "public_domain_state",
        },
        corpora_root=None,
        client=None,
    )
    assert pre_res["status"] == "excluded"
    assert pre_res["reason"] == "invalid_pre_normalized_prefix"


def test_r4_b3_turkish_silver_bucket_and_nested_query_urls() -> None:
    turkish_url = "r2://s\u0130lver/v1/tabular/bad_upstream.parquet"
    assert source_id(turkish_url) == "silver/v1/tabular/bad_upstream.parquet"

    held_key = "raw/tx/held_report.pdf"
    catalog = catalog_by_key([{"r2_key": held_key, "allow_public_silver": False}])
    nested_held_url = f"https://proxy.example.org/fetch?next=https://example.gov/{held_key}"
    assert public_raw_denial(nested_held_url, source_catalog=catalog) == HELD
    assert (
        carry_forward_denial(
            {"raw_r2_keys": [], "source_urls": [nested_held_url]},
            None,
            None,
            source_catalog=catalog,
        )
        == HELD
    )

    nested_silver_url = (
        "https://cdn.example.org/fetch?src="
        "https://cdn.example.org/silver/v1/tabular/sub/../bad_upstream.parquet"
    )
    result = _merge(
        {
            "turkish_consumer": {"source_urls": [turkish_url]},
            "nested_consumer": {"source_urls": [nested_silver_url]},
            "bad_upstream": {"raw_r2_keys": [LOCKED]},
            "safe": {},
        }
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe")}
    assert result.exclusions[_silver("bad_upstream")]["reason"] == RING1
    assert (
        result.exclusions[_silver("turkish_consumer")]["reason"] == "excluded_upstream_silver_input"
    )
    assert (
        result.exclusions[_silver("nested_consumer")]["reason"] == "excluded_upstream_silver_input"
    )

    deep_url = "https://a.example/x"
    for idx in range(6):
        deep_url = f"https://h{idx}.example/p?next={deep_url}"
    with pytest.raises(InvalidSourceKey):
        inspect_non_bucket_url(deep_url)


@pytest.mark.parametrize("bad_count", [1.9, 2.0, float("nan"), np.bool_(True), np.bool_(False)])
def test_r4_tightening_float_and_numpy_bool_key_counts_fail_closed(bad_count: Any) -> None:
    art = {"raw_r2_keys": [CLEAN], "raw_r2_key_count": bad_count}
    assert incomplete_keys(art)
    assert carry_forward_denial(art, None, None, source_catalog=None) == "raw_r2_keys_truncated"


@pytest.mark.parametrize(
    "uri",
    [
        "r2://silver//v1/tabular/bad_upstream.parquet",
        "r2://s\u0130lver//v1/tabular/bad_upstream.parquet",
        "r2://silver/./v1/tabular/bad_upstream.parquet",
        "r2://silver/a/../v1/tabular/bad_upstream.parquet",
    ],
)
def test_r5_b1_silver_bucket_normalized_v1_preserves_identity(uri: str) -> None:
    assert source_id(uri) == "silver/v1/tabular/bad_upstream.parquet"
    assert is_silver_namespace_key(uri)
    result = _merge(
        {
            "consumer": {"source_urls": [uri]},
            "bad_upstream": {"raw_r2_keys": [LOCKED]},
            "safe": {},
        }
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe")}
    assert result.exclusions[_silver("consumer")]["reason"] == "excluded_upstream_silver_input"


def test_r5_b2_pre_normalized_rejects_url_and_encoded_silver_v1_keys() -> None:
    encoded_url = "https://example.org/silver%2Fv1/tabular/x_public_k11.parquet"
    assert is_silver_namespace_key(encoded_url)
    with pytest.raises(ValueError, match="silver/v1/|silver_private"):
        _validate_pre_normalized_payload(_pre_norm_doc({"r2_key": encoded_url}))

    clean_web_url = "https://example.org/county/summary_public_k11.parquet"
    with pytest.raises(ValueError, match="valid R2 object key"):
        _validate_pre_normalized_payload(_pre_norm_doc({"r2_key": clean_web_url}))


def test_r5_b3_bare_query_and_fragment_nested_urls_screened() -> None:
    held_key = "raw/tx/held_report.pdf"
    catalog = catalog_by_key([{"r2_key": held_key, "allow_public_silver": False}])

    bare_query_held = f"https://proxy.example.org/fetch?https://example.gov/{held_key}"
    frag_held = f"https://proxy.example.org/fetch#https://example.gov/{held_key}"
    for url in (bare_query_held, frag_held):
        assert public_raw_denial(url, source_catalog=catalog) == HELD
        assert (
            carry_forward_denial(
                {"raw_r2_keys": [], "source_urls": [url]},
                None,
                None,
                source_catalog=catalog,
            )
            == HELD
        )

    for file_nested in (
        "https://proxy.example.org/fetch?file:///etc/passwd",
        "https://proxy.example.org/fetch#file:///etc/passwd",
        "https://proxy.example.org/fetch?file://localhost/etc/passwd",
    ):
        assert classify_raw_object_disposition(file_nested).disposition == HELD
        assert public_denial(file_nested) == HELD
        assert public_raw_denial(file_nested) == HELD
        assert (
            carry_forward_denial(
                {"raw_r2_keys": [], "source_urls": [file_nested]},
                None,
                None,
                source_catalog=None,
            )
            == HELD
        )


def test_r5_tightening_resume_evicts_prior_quarantined_and_manual_gate_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr.resolve_ocr_engine",
        lambda *_a, **_kw: ("tesseract", "tesseract"),
    )
    monkeypatch.setattr(
        "r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr.assert_disk_headroom",
        lambda *_a, **_kw: None,
    )
    out_dir = tmp_path / "ocr_resume"
    out_dir.mkdir(parents=True, exist_ok=True)
    manual_gate_key = next(iter(KNOWN_MANUAL_REVIEW_GATES))
    prior_upper_extra = "RAW/tx/counts.pdf"
    prior_upper_gate = f"{manual_gate_key.upper()}::scan.pdf"
    prior_safe = "raw/tx/still_safe.pdf"

    def _schema_row(schema: pa.Schema, overrides: dict[str, Any]) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for field in schema:
            if field.name in overrides:
                row[field.name] = overrides[field.name]
            elif pa.types.is_boolean(field.type):
                row[field.name] = False
            elif pa.types.is_integer(field.type):
                row[field.name] = 0
            elif pa.types.is_floating(field.type):
                row[field.name] = 0.0
            else:
                row[field.name] = ""
        return row

    pq.write_table(
        pa.Table.from_pylist(
            [
                _schema_row(
                    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
                    {"source_r2_key": k, "source_sha256": "a" * 64},
                )
                for k in (prior_upper_extra, prior_upper_gate, prior_safe)
            ],
            schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        ),
        out_dir / "sum.parquet",
    )
    pq.write_table(
        pa.Table.from_pylist(
            [
                _schema_row(PDF_TABLE_ROWS_ARROW_SCHEMA, {"source_r2_key": k})
                for k in (prior_upper_extra, prior_upper_gate, prior_safe)
            ],
            schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        ),
        out_dir / "tbl.parquet",
    )
    (out_dir / "sum.parquet.sha256.json").write_text(
        json.dumps(
            {
                "parser_version": adapter_parser_version("archive_pdf_ocr"),
                "visibility": "public",
                "extra_meta": {"extractor_tool": OCR_EXTRACTOR_TOOL, "dpi": 180},
            }
        ),
        encoding="utf-8",
    )

    empty_df = pd.DataFrame(columns=["source_r2_key", "source_sha256", "needs_ocr", "pii_flagged"])
    run_archive_pdfs_ocr(
        empty_df,
        out_dir=out_dir,
        summary_filename="sum.parquet",
        tables_filename="tbl.parquet",
        client=None,
        allow_empty_catalog=True,
        extra_quarantine={CLEAN: "manual_hold"},
        resume=True,
        private_enclave=False,
    )
    remaining = set(pd.read_parquet(out_dir / "sum.parquet")["source_r2_key"].tolist())
    assert remaining == {prior_safe}
