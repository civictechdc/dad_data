"""Public intake must make the same decision for every spelling of a source."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from h1_fixtures import (
    _df_to_parquet_bytes,
    _MockR2Client,
    _stage_enclave_object,
    _write_schema_catalog,
)
import numpy as np
import pandas as pd
import pytest
from test_publish_dry_run_merge import _ReadOnlyMockR2Client

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_enclave import _evaluate_one_enclave_artifact
from r2_silver_intake.cli._h1_lineage import _extract_lineage_provenance
from r2_silver_intake.cli._h1_pre_normalized import _evaluate_one_pre_normalized
from r2_silver_intake.cli._h1_sources import (
    _extract_r2_key_from_url,
    _sanitize_public_excluded_fields,
)
from r2_silver_intake.cli._pdf_ocr_selection import public_ocr_denials, select_ocr_candidates
from r2_silver_intake.cli._release_clearance import carry_forward_denial, incomplete_keys
from r2_silver_intake.cli._release_common import PRE_NORMALIZED_SCHEMA_VERSION
from r2_silver_intake.cli._release_lineage import (
    _extract_receipt_lineage_from_dict,
    _hydrate_carried_forward_lineage_entries,
)
from r2_silver_intake.cli._release_merge import _propagate_exclusions, prepare_live_carry_forward
from r2_silver_intake.cli._release_provenance import _validate_pre_normalized_payload
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    promotion_block,
    public_denial,
    public_raw_denial,
    referenced_keys,
    referenced_urls,
)
from r2_silver_intake.cli._source_keys import (
    InvalidSourceKey,
    canonical_source_key,
    inspect_non_bucket_url,
    source_id,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr import (
    _materialize_parent_object,
    run_archive_pdfs_ocr,
)
from r2_silver_intake.cli.private_silver_promotion import (
    ParquetInspection,
    evaluate_private_silver_artifact,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
from r2_silver_intake.common import stamp_parquet_receipt
from r2_silver_intake.intake.oracle import KNOWN_MANUAL_REVIEW_GATES, KNOWN_MISLABELED_MIRROR_KEYS

RING1 = "ring1_enclave_permanent"
HELD = "quarantine_unreviewed"
CLEAN = "raw/tx/counts.pdf"
LOCKED = "raw/fetched-tier-bc/tier1_pa/mail_ballots/scan.pdf"
PRIVATE = "silver_private/v1/tabular/input.parquet"


def _row(key: str, flag: Any = False) -> dict[str, Any]:
    return dict(source_r2_key=key, source_sha256="a" * 64, needs_ocr=True, pii_flagged=flag)


@pytest.mark.parametrize(
    "key",
    [
        LOCKED.upper(),
        "R2://bucket/RAW/%66etched-tier-bc/tier1_pa/mail_ballots/scan.pdf",
        "./raw/tx/../fetched-tier-bc/tier1_pa/mail_ballots/scan.pdf",
        "raw/pa/2024%5FDeficiency%5FList.pdf",
        "raw/tx/canvass_%70ii.pdf",
        "raw/tx/canvass_%2570ii.pdf",
        "folder/registration%5Frepair.csv",
        "raw/tx/../..//poll_book.csv",
        "SILVER_PRIVATE/v1/result.pdf",
    ],
)
def test_raw_taxonomy_and_ocr_deny_aliases_before_resume(key: str) -> None:
    assert classify_raw_object_disposition(key).disposition == RING1
    candidates, skipped = select_ocr_candidates(
        pd.DataFrame([_row(key)]), already_processed_keys={key}
    )
    assert not candidates
    assert skipped == [{"r2_key": key, "reason": RING1}]


@pytest.mark.parametrize(
    "key",
    [
        "raw/tx/%",
        "raw/%zz/file",
        "raw/%FF.pdf",
        "raw/%2500.pdf",
        "raw/\x00name",
        "raw/../../escape",
        "a.zip::%252e%252e%252fescape.pdf",
        "a.zip::Silver_Private/../scan.pdf",
        "a.zip:: ::scan.pdf",
        "::scan.pdf",
        "a.zip::",
        "R2://bucket",
    ],
)
def test_malformed_sources_are_not_public(key: str) -> None:
    assert not classify_raw_object_disposition(key).allow_public_silver
    assert public_raw_denial(key)
    assert carry_forward_denial({"raw_r2_keys": [key]}, None, None, source_catalog=None)


@pytest.mark.parametrize("member", [LOCKED, "sIlVeR_pRiVaTe/report.zip", "poll_book.zip"])
def test_archive_checks_each_member_even_inside_another_archive(member: str) -> None:
    key = f"raw/outer.zip :: {member} :: reports.zip :: scan.pdf"
    assert public_ocr_denials([_row(key)]) == {key: RING1}


@pytest.mark.parametrize("held", ["outer.zip", "inner.zip", "outer.zip::inner.zip", "scan.pdf"])
def test_archive_checks_catalog_at_each_depth(held: str) -> None:
    key = "R2://bucket/OUTER.zip :: ./Inner.zip :: scan.pdf"
    catalog = catalog_by_key([{"r2_key": held, "allow_public_silver": False}])
    assert public_raw_denial(key, source_catalog=catalog) == HELD


def test_catalog_aliases_cannot_bypass_or_replace_a_review() -> None:
    record = {"r2_key": "R2://bucket/./RAW//Tx/%2563ounts.pdf", "status": "hold"}
    catalog = catalog_by_key([record])
    assert catalog == {CLEAN: record}
    assert public_raw_denial("RAW/tx/tmp/../counts.pdf", source_catalog=catalog) == HELD
    with pytest.raises(ValueError, match="duplicate"):
        catalog_by_key([record, {"r2_key": CLEAN}])
    assert referenced_keys({"derived_from": record["r2_key"]}) == {"RAW/Tx/counts.pdf"}


@pytest.mark.parametrize("flag", ["", "false", 0, None, float("nan")])
def test_ocr_cannot_treat_non_boolean_as_clear(flag: Any) -> None:
    assert public_ocr_denials([_row(CLEAN, flag)]) == {CLEAN: HELD}


def test_archive_whitespace_cannot_hide_held_part() -> None:
    source = "raw/tx/reports.zip"
    key = source + "  :: scan.pdf"
    part = source + ".part002"
    catalog = catalog_by_key([{"r2_key": part, "quarantined": True}])
    denied = public_ocr_denials([_row(key)], parts={source: [part]}, source_catalog=catalog)
    assert denied == {key: HELD}


def test_aliases_cannot_complete_a_short_source_list() -> None:
    art = {"raw_r2_keys": [CLEAN, "R2://bucket/RAW/tx/./%63ounts.pdf"], "raw_r2_key_count": 2}
    assert incomplete_keys(art)
    assert carry_forward_denial(art, None, None, source_catalog=None) == "raw_r2_keys_truncated"


@pytest.mark.parametrize(
    "fields",
    [
        {"derived_from": LOCKED},
        {"extra_meta": {"derived_from": [LOCKED]}},
        {"extra_meta": {"derived_from": {LOCKED: "digest"}}},
    ],
)
def test_derived_sources_are_checked_even_with_a_clean_raw_list(fields: dict) -> None:
    assert referenced_keys(fields) == {LOCKED}
    assert (
        carry_forward_denial({"raw_r2_keys": [CLEAN], **fields}, None, None, source_catalog=None)
        == RING1
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/pa/2024_Deficiency_List.pdf",
        "https://example.org/pa/2024%255FDeficiency%5FList.pdf",
        "https://example.org/files/registration%5Frepair.csv",
        "https://example.org/counts.csv?report=pii",
        "https://example.org/raw/%66etched-tier-bc/tier1_pa/mail_ballots/scan.pdf",
        "https://example.org/silver%5Fprivate/v1/result.pdf",
    ],
)
def test_url_only_lineage_still_requires_clearance(url: str) -> None:
    art = {"raw_r2_keys": [], "source_urls": [url]}
    assert carry_forward_denial(art, None, None, source_catalog=None)
    art["source_urls"] = ["https://example.org/county/counts.csv"]
    assert carry_forward_denial(art, None, None, source_catalog=None) is None


def _silver(name: str) -> str:
    return f"silver/v1/tabular/{name}.parquet"


def _merge(records: dict[str, dict], *, receipts: dict | None = None, prior: dict | None = None):
    client = _ReadOnlyMockR2Client()
    artifacts = []
    for name, record in records.items():
        key = _silver(name)
        sha, md5, size = client.put_raw(key, b"synthetic table")
        art = dict(
            silver_r2_key=key,
            parquet_bytes=size,
            parquet_md5=md5,
            parquet_sha256=sha,
            adapter_id="tabular",
            parser_version="v1",
            row_count=1,
            raw_r2_keys=[CLEAN],
        )
        artifacts.append({**art, **record})
        if receipts and name in receipts:
            receipt = {"parquet_sha256": sha, **receipts[name]}
            client.put_raw(f"{key}.sha256.json", json.dumps(receipt).encode())
    result = prepare_live_carry_forward(
        live_catalog={"families": {"tabular": {"artifacts": artifacts}}},
        existing_objects={obj.key: obj for obj in client.list_objects()},
        staged_keys=set(),
        staged_base_keys=set(),
        explicit_prune_keys=set(),
        client=client,
        prior_lineage_map=prior,
    )
    assert not client.write_ops
    return result


def test_private_evidence_survives_until_the_public_decision() -> None:
    result = _merge(
        {
            "art": {"extra": {"note": PRIVATE.upper()}},
            "prior": {},
            "hydrated": {"raw_r2_keys": []},
            "safe": {},
        },
        prior={_silver("prior"): {"source_urls": [f"r2://bucket/{PRIVATE}"]}},
        receipts={
            "hydrated": {"raw_sha256": {CLEAN: "a" * 64}, "extra_meta": {"derived_from": [PRIVATE]}}
        },
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe")}
    assert set(result.exclusions) == {_silver(name) for name in ("art", "prior", "hydrated")}
    assert all(
        e["reason"] in {RING1, "silver_private_provenance"} for e in result.exclusions.values()
    )
    assert PRIVATE not in json.dumps(result.exclusions)


def test_exclusions_propagate_to_consumers_in_reverse_order() -> None:
    result = _merge(
        {
            "relative": {"source_urls": ["./" + _silver("consumer")]},
            "consumer": {"source_urls": [f"https://example.org/{_silver('last')}"]},
            "last": {"source_urls": [f"R2://bucket/{_silver('middle').upper()}"]},
            "middle": {"extra_meta": {"derived_from": [_silver("first")]}},
            "first": {"raw_r2_keys": [_silver("unsafe").replace("unsafe", "%75nsafe")]},
            "unsafe": {"raw_r2_keys": [LOCKED]},
            "independent": {"derived_from": _silver("safe")},
            "safe": {},
        }
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe"), _silver("independent")}
    assert result.exclusions[_silver("unsafe")]["reason"] == RING1
    for name in ("first", "middle", "last", "consumer", "relative"):
        assert result.exclusions[_silver(name)]["reason"] == "excluded_upstream_silver_input"


def test_a_digest_without_a_source_key_does_not_establish_provenance() -> None:
    fields = {"raw_sha256": "a" * 64, "raw_input_sha256": "b" * 64}
    assert not referenced_keys(fields)
    assert carry_forward_denial(fields, None, None, source_catalog=None) == "missing_raw_sources"


# ---------------------------------------------------------------------------
# Regression tests for Findings 1-6 (blind security review on PR #214)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["source_r2_key", "raw_r2_key", "r2_key", "key"])
def test_finding1_singular_key_fields_screen_https_urls(field: str) -> None:
    bad_url = "https://example.org/pa/2024_Deficiency_List.pdf"
    record = {"raw_r2_keys": [CLEAN], field: bad_url}
    assert bad_url in referenced_urls(record)
    assert carry_forward_denial(record, None, None, source_catalog=None)
    assert public_denial(CLEAN, record)


@pytest.mark.parametrize(
    "source_url",
    [
        "s3://bucket/raw/fetched-tier-bc/pa_voter_file/report.csv",
        "s3://bucket/silver%5Fprivate/v1/input.parquet",
        "ftp://example.org/2024_Deficiency_List.pdf",
        "fetched-tier-bc/pa_voter_file/report.csv",
        "fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "gs://bucket/raw/pa/2024_Deficiency_List.pdf",
    ],
)
def test_finding1_non_http_non_r2_source_urls_are_screened(source_url: str) -> None:
    art = {"raw_r2_keys": [CLEAN], "source_urls": [source_url]}
    assert carry_forward_denial(art, None, None, source_catalog=None)


def test_finding1_s3_silver_source_url_propagates_transitive_exclusions() -> None:
    result = _merge(
        {
            "consumer": {"source_urls": [f"s3://bucket/{_silver('bad')}"]},
            "bad": {"raw_r2_keys": [LOCKED]},
            "safe": {},
        }
    )
    assert set(result.artifacts) == set(result.lineage) == {_silver("safe")}
    assert result.exclusions[_silver("bad")]["reason"] == RING1
    assert result.exclusions[_silver("consumer")]["reason"] == "excluded_upstream_silver_input"


@pytest.mark.parametrize(
    "key",
    [
        r"r2://bucket\raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        r"s3://bucket\raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "raw/outer.zip::fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
    ],
)
def test_finding2_backslash_bucket_and_rawless_ring1_prefixes_blocked(key: str) -> None:
    assert classify_raw_object_disposition(key).disposition == RING1
    assert public_raw_denial(key) == RING1


def test_finding2_https_url_with_rawless_ring1_prefix_blocked() -> None:
    url = "https://example.org/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf"
    art = {"raw_r2_keys": [], "source_urls": [url]}
    assert carry_forward_denial(art, None, None, source_catalog=None) == RING1


@pytest.mark.parametrize(
    "key",
    [
        "./Silver_Private/../scan.pdf",
        "./silver%5Fprivate/../raw/tx/counts.pdf",
        "raw/foo/silver_private/../bar.pdf",
        "a.zip::./Silver_Private/../scan.pdf",
        "raw/fetched-tier-bc/tier1_pa/mail_ballots/../counts.pdf",
        "./fetched-tier-bc/tier1_pa/mail_ballots/../counts.pdf",
    ],
)
def test_finding3_dotdot_traversal_leaving_private_or_ring1_fails_closed(key: str) -> None:
    with pytest.raises(InvalidSourceKey):
        canonical_source_key(key)
    assert not classify_raw_object_disposition(key).allow_public_silver
    assert public_raw_denial(key) in {HELD, RING1}
    assert public_denial(key) in {HELD, RING1}


def test_finding3_percent_encoded_silver_private_detected_everywhere() -> None:
    encoded = "r2://bucket/silver%5Fprivate/v1/tabular/input.parquet"
    double_encoded = "r2://bucket/silver%255Fprivate/v1/tabular/input.parquet"
    assert _contains_silver_private(encoded)
    assert _contains_silver_private(double_encoded)
    assert not _contains_silver_private("99% turnout in county")

    # _extract_receipt_lineage_from_dict drops percent-encoded silver_private refs in public mode.
    lin = _extract_receipt_lineage_from_dict(
        {
            "source_urls": [encoded, f"r2://bucket/{CLEAN}"],
            "extra_meta": {"derived_from": [double_encoded]},
        },
        visibility="public",
    )
    assert encoded not in lin["source_urls"]
    assert all("silver" not in k.lower() for k in lin["raw_r2_keys"])

    # _hydrate_carried_forward_lineage_entries refuses percent-encoded silver_private in receipts.
    client = _ReadOnlyMockR2Client()
    ark = _silver("hydrated_encoded")
    pq_sha, pq_md5, pq_sz = client.put_raw(ark, b"synthetic")
    rec_key = f"{ark}.sha256.json"
    client.put_raw(
        rec_key,
        json.dumps(
            {
                "parquet_sha256": pq_sha,
                "raw_sha256": {CLEAN: "a" * 64},
                "source_urls": [encoded],
            }
        ).encode(),
    )
    existing = {obj.key: obj for obj in client.list_objects()}
    art = {
        "silver_r2_key": ark,
        "receipt_r2_key": rec_key,
        "parquet_sha256": pq_sha,
        "parquet_md5": pq_md5,
        "parquet_bytes": pq_sz,
        "raw_r2_keys": [],
        "raw_r2_key_count": 1,
        "raw_r2_keys_truncated": True,
    }
    with pytest.raises(ValueError, match="silver_private"):
        _hydrate_carried_forward_lineage_entries(
            family_items=[("tabular", {"artifacts": [art]})],
            carried_keys={ark},
            lineage_entries={},
            prior_lineage_map={},
            existing_objects=existing,
            client=client,
            bucket="bucket",
            hydrate_workers=1,
            visibility="public",
        )


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("raw/pa/2024_Deficiency%5FList.pdf", "individual_pii_detected"),
        ("raw/tx/canvass_%70ii.pdf", "individual_pii_detected"),
        ("silver%5Fprivate/v1/tabular/input.parquet", RING1),
        ("fetched-tier-bc/tier1_pa/mail_ballots/x.pdf", RING1),
        ("raw/tx/poll_book.csv", RING1),
        ("raw/tx/bad%zz.zip", HELD),
    ],
)
def test_finding4_public_denial_and_promotion_block_canonicalize_keys(
    key: str, expected: str
) -> None:
    assert public_denial(key) == expected
    assert promotion_block(key, {"license_class": "public_domain_state"}) == expected


def test_finding5_case_insensitive_misfiled_and_mislabeled_lookups() -> None:
    upper_cumberland = (
        "RAW/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__cumberland__CumberlandMDCVRHouse.csv.gz"
    )
    disp = classify_raw_object_disposition(upper_cumberland)
    assert disp.disposition == "quarantine_misfiled"
    assert not disp.allow_public_silver
    assert public_raw_denial(upper_cumberland) == "quarantine_misfiled"

    sample_mislabel = next(iter(KNOWN_MISLABELED_MIRROR_KEYS))
    upper_mislabel = sample_mislabel.upper()
    disp2 = classify_raw_object_disposition(upper_mislabel)
    assert disp2.disposition == "quarantine_misfiled"
    assert not disp2.allow_public_silver


def test_finding6_malformed_source_id_callers_fail_closed_without_crash(tmp_path: Path) -> None:
    bad_key = "raw/tx/bad%zz.zip"

    # 1. _pdf_ocr_selection.public_ocr_denials (lines 53 & 57)
    denials = public_ocr_denials(
        [_row(f"{bad_key}::scan.pdf"), _row(CLEAN)],
        prior_keys=[bad_key],
        parts={bad_key: [LOCKED]},
    )
    assert denials[f"{bad_key}::scan.pdf"] == HELD
    assert denials[bad_key] == HELD
    assert CLEAN not in denials

    # 2. audit_silver_outputs.audit_silver_directory (line 331)
    root = tmp_path / "v1"
    table = root / "tabular" / "bad_key.parquet"
    table.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"county": ["Test"], "votes": [100], "source_r2_key": [bad_key]}).to_parquet(
        table, index=False
    )
    stamp_parquet_receipt(
        table,
        source_urls=[f"r2://test/{CLEAN}"],
        raw_sha256={CLEAN: "a" * 64},
        adapter_id="counts",
        parser_version="counts@1.0",
    )
    audit = audit_silver_directory(root, visibility="public", require_receipts=True, workers=1)
    assert audit["verdict"] == "FAIL"
    assert any(
        f["gate"] == "promotion_clearance_missing" and f.get("reason") == HELD
        for f in audit["p0_failures"]
    )

    # 3. _release_merge._propagate_exclusions (line 357)
    reasons = {bad_key: HELD}
    _propagate_exclusions(
        candidates={bad_key: ("tabular", {"silver_r2_key": bad_key})},
        dependents={},
        reasons=reasons,
        explicit_prune_keys={bad_key},
    )
    assert reasons[bad_key] == HELD

    # 4. _h1_enclave._evaluate_one_enclave_artifact (line 396 & catalog referenced_keys)
    client = _MockR2Client()
    enclave_art = _stage_enclave_object(
        client,
        family="tabular",
        filename="priv_tab_badkey.parquet",
        df=pd.DataFrame({"county": ["Test"], "votes": [100], "source_r2_key": [bad_key]}),
        raw_r2_keys=[CLEAN],
    )
    schema = _write_schema_catalog(tmp_path / "schema.parquet", [{"r2_key": CLEAN}])
    enclave_res = _evaluate_one_enclave_artifact(
        family="tabular",
        artifact=enclave_art,
        schema_catalog_path=schema,
        schema_lookup={CLEAN: {"license_class": "public_domain_state"}},
        out_stage=tmp_path / "stage",
        client=client,
        local_corpora_root=None,
        bucket=client.bucket,
    )
    assert enclave_res["status"] == "excluded"
    assert enclave_res["excluded_reason"] == HELD

    # 5. _h1_pre_normalized._evaluate_one_pre_normalized (line 332)
    pre_key = "raw/stats/pre_badkey.parquet"
    pre_sha, _, pre_sz = client.put_raw(
        pre_key,
        _df_to_parquet_bytes(
            pd.DataFrame({"county": ["Test"], "votes": [100], "source_r2_key": [bad_key]})
        ),
    )
    pre_res = _evaluate_one_pre_normalized(
        record={
            "r2_key": pre_key,
            "source_group": "stats",
            "license_class": "public_domain_state",
            "stored_bytes": pre_sz,
            "sha256": pre_sha,
        },
        corpora_root=None,
        client=client,
        schema_lookup={pre_key: {"license_class": "public_domain_state"}},
        bucket=client.bucket,
    )
    assert pre_res["status"] == "excluded"
    assert pre_res["reason"] == HELD

    # 6. private_silver_promotion.evaluate_private_silver_artifact (line 323)
    priv_res = evaluate_private_silver_artifact(
        family="tabular",
        artifact={
            "silver_r2_key": "silver_private/v1/tabular/badkey.parquet",
            "raw_r2_keys": [bad_key],
            "license_class": "public_domain_state",
        },
        schema_lookup={CLEAN: {"license_class": "public_domain_state"}},
        parquet_inspector=lambda *_: ParquetInspection(columns=("county", "votes"), row_count=20),
    )
    assert priv_res["disposition"] == "hold_explicit_review"
    assert priv_res["reason"] == HELD


# ---------------------------------------------------------------------------
# Regression tests for R3 blind review blockers (B1-B5) & secondary hardening (S1-S5)
# ---------------------------------------------------------------------------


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
    # Legitimate pre-aggregated k>=11 public summary passes validation.
    validated = _validate_pre_normalized_payload(_pre_norm_doc({}))
    assert validated["summary"]["admitted_count"] == 1

    # Hard-blocked raw_r2_keys on a pre-agg summary STILL fail closed.
    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(_pre_norm_doc({"raw_r2_keys": ["raw/tx/poll_book.csv"]}))

    # Hard-blocked non-pre-agg r2_key STILL fails closed.
    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(
            _pre_norm_doc(
                {"r2_key": "companions-cache/eavs_big_harvests/w5/ny_socrata_filers.parquet"}
            )
        )

    # Ring-1 permanent prefix STILL fails closed even with a _public_k11.parquet suffix.
    with pytest.raises(ValueError, match="clearance"):
        _validate_pre_normalized_payload(
            _pre_norm_doc(
                {"r2_key": "raw/fetched-tier-bc/d6_voter_panel/summary_public_k11.parquet"}
            )
        )

    # Percent/NFKC-encoded silver_private in pre-normalized payload STILL fails closed.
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
    # Even a clean web URL cannot pass as an OCR R2 key.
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
        # Exact Ring-1 directory prefix with and without trailing slash
        "raw/fetched-tier-bc/tier1_pa/mail_ballots/",
        "raw/fetched-tier-bc/tier1_pa/mail_ballots",
        # Archive delimiter '!/'
        "raw/public/outer.zip!/raw/fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        # Bucket/host-split Ring-1 prefixes & bare inner subpaths
        "s3://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        r"r2://fetched-tier-bc\tier1_pa\mail_ballots\x.pdf",
        "s3://pa_voter_file/report.csv",
        "gs://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "ftp://fetched-tier-bc/tier1_pa/mail_ballots/x.pdf",
        "tier1_pa/mail_ballots/x.pdf",
        "browser_harvest/ga_absentee/roll.csv",
        # URL with leading bucket/mount segment and URL query string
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
    # S1: malformed raw_r2_key_count fails closed in incomplete_keys & carry_forward_denial.
    bad_count_art = {"raw_r2_keys": [CLEAN], "raw_r2_key_count": "not-an-int"}
    assert incomplete_keys(bad_count_art)
    assert incomplete_keys({"raw_r2_keys": [CLEAN], "raw_r2_key_count": True})
    assert (
        carry_forward_denial(bad_count_art, None, None, source_catalog=None)
        == "raw_r2_keys_truncated"
    )

    # S2: _materialize_parent_object handles InvalidSourceKey on parent_key without crashing.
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

    # S3: extra_quarantine lookup in select_ocr_candidates is case-insensitive / canonicalized.
    cands, skipped = select_ocr_candidates(
        pd.DataFrame([_row("RAW/tx/counts.pdf")]),
        extra_quarantine={CLEAN: "manual_hold"},
    )
    assert not cands
    assert skipped == [{"r2_key": "RAW/tx/counts.pdf", "reason": "manual_hold"}]

    # S4: file:// URLs (including file://localhost/...) are unconditionally denied.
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

    # S5: rind regexes match with or without leading raw/ and at segment boundaries.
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


# ---------------------------------------------------------------------------
# Regression tests for R4 review fixes (Blockers 1-3 + tightening notes)
# ---------------------------------------------------------------------------


def test_r4_b1_mixed_ascii_and_fullwidth_percent_silver_private_caught() -> None:
    mixed = "100% legit/silver\uff055fprivate/v1/a.parquet"
    assert _contains_silver_private(mixed)
    assert not classify_raw_object_disposition(mixed).allow_public_silver
    assert public_denial(mixed) == RING1
    assert carry_forward_denial({"raw_r2_keys": [mixed]}, None, None, source_catalog=None)
    # Tightening note: _sanitize_public_excluded_fields also scrubs NFKC/%-encoded silver_private.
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
    # 3b: r2://s\u0130lver/v1/... preserves silver/v1/... identity and propagates exclusion.
    turkish_url = "r2://s\u0130lver/v1/tabular/bad_upstream.parquet"
    assert source_id(turkish_url) == "silver/v1/tabular/bad_upstream.parquet"

    # 3c: nested query URL hits catalog hold on target path.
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

    # 3c: nested query URL with sub/../ normalizes and cascades transitive Silver exclusion.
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

    # Excessive nested URL depth fails closed.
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
