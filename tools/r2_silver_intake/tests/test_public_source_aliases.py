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
import pandas as pd
import pytest
from test_publish_dry_run_merge import _ReadOnlyMockR2Client

from r2_silver_intake.cli._audit_context import _contains_silver_private
from r2_silver_intake.cli._h1_enclave import _evaluate_one_enclave_artifact
from r2_silver_intake.cli._h1_pre_normalized import _evaluate_one_pre_normalized
from r2_silver_intake.cli._pdf_ocr_selection import public_ocr_denials, select_ocr_candidates
from r2_silver_intake.cli._release_clearance import carry_forward_denial, incomplete_keys
from r2_silver_intake.cli._release_lineage import (
    _extract_receipt_lineage_from_dict,
    _hydrate_carried_forward_lineage_entries,
)
from r2_silver_intake.cli._release_merge import _propagate_exclusions, prepare_live_carry_forward
from r2_silver_intake.cli._ring0_clearance import (
    catalog_by_key,
    promotion_block,
    public_denial,
    public_raw_denial,
    referenced_keys,
    referenced_urls,
)
from r2_silver_intake.cli._source_keys import InvalidSourceKey, canonical_source_key
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.private_silver_promotion import (
    ParquetInspection,
    evaluate_private_silver_artifact,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition
from r2_silver_intake.common import stamp_parquet_receipt
from r2_silver_intake.intake.oracle import KNOWN_MISLABELED_MIRROR_KEYS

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
        pd.DataFrame([_row(key)]),
        source_catalog={},
        allow_empty_catalog=True,
        already_processed_keys={key},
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
