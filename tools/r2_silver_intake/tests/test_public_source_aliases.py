"""Public intake must make the same decision for every spelling of a source."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pytest
from test_publish_dry_run_merge import _ReadOnlyMockR2Client

from r2_silver_intake.cli._pdf_ocr_selection import public_ocr_denials, select_ocr_candidates
from r2_silver_intake.cli._release_clearance import carry_forward_denial, incomplete_keys
from r2_silver_intake.cli._release_merge import prepare_live_carry_forward
from r2_silver_intake.cli._ring0_clearance import catalog_by_key, public_raw_denial, referenced_keys
from r2_silver_intake.cli.raw_disposition_taxonomy import classify_raw_object_disposition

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
