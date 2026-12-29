"""Unit tests for raw disposition taxonomy, extended prefix reconciliation, and dedup planning."""

from __future__ import annotations

import hashlib
import json

import pytest

from r2_silver_intake.cli import (
    R2ObjectInfo,
    StreamVerificationResult,
    assert_no_private_leaks,
    classify_license,
    derive_category_and_source_group,
    verify_etag_and_size,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import (
    CUMBERLAND_NJ_2024_CVR_KEY,
    DEDUP_PLAN_SCHEMA_VERSION,
    MISFILED_NJ_MD_CUMBERLAND_KEYS,
    RECOVERABLE_TAR_CVR_KEYS,
    build_etag_duplicate_summary,
    build_r2_dedup_dryrun_plan,
    classify_extended_raw_license,
    classify_raw_object_disposition,
    compute_etag_duplicate_groups,
    verify_cumberland_nj_2024_pii_guard,
)
from r2_silver_intake.cli.reconcile_raw_archive import reconcile_raw_archive
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


def _hashes(payload: bytes) -> tuple[str, str, int]:
    return (
        hashlib.sha256(payload).hexdigest(),
        hashlib.md5(payload).hexdigest(),
        len(payload),
    )


def _make_stream_fetcher(blobs: dict[str, bytes]):
    def _fetch(
        key: str,
        expected_size: int | None,
        expected_etag: str | None,
        capture_max_bytes: int,
    ) -> StreamVerificationResult:
        raw = blobs[key]
        sha_hex, md5_hex, size = _hashes(raw)
        verify_etag_and_size(
            key=key,
            expected_size=expected_size,
            actual_size=size,
            expected_etag=expected_etag,
            actual_md5=md5_hex,
        )
        return StreamVerificationResult(
            key=key,
            size=size,
            sha256=sha_hex,
            md5=md5_hex,
            etag=md5_hex,
            body=raw if capture_max_bytes > 0 and size <= capture_max_bytes else None,
        )

    return _fetch


@pytest.mark.parametrize(
    ("r2_key", "expected_disposition", "expected_allow_public"),
    [
        (
            "raw/fetched-tier-bc/tier9_tarrant_2024g_ballots/ballots_90b68412018ad430.zip.part000",
            "permanent_rind_skip",
            False,
        ),
        (
            "raw/fetched-tier-bc/p2/w7b_precinct_rdh/das_ppmf_replicate_canary/"
            "PPMF20_10_PER.csv.gz.part000",
            "permanent_rind_skip",
            False,
        ),
        (
            "raw/fetched-tier-bc/openstates_pgdump/2026-12-public.pgdump.part000",
            "permanent_rind_skip",
            False,
        ),
        (
            "raw/fetched-tier-bc/d6_voter_panel/sentinel_voter_churn_k11/"
            "VR_Snapshot_20241105.zip.part000",
            "ring1_enclave_permanent",
            False,
        ),
        (
            "raw/fetched-tier-bc/pa_voter_file/Statewide.zip.part000",
            "ring1_enclave_permanent",
            False,
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
            "pre2024__cumberland__CumberlandMDCVRHouse.csv.gz",
            "quarantine_misfiled",
            False,
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
            "pre2024__cumberland__CumberlandMDCVRPresident.csv.gz",
            "quarantine_misfiled",
            False,
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
            "pre2024__cumberland__CumberlandMDCVRSenator.csv.gz",
            "quarantine_misfiled",
            False,
        ),
        (
            CUMBERLAND_NJ_2024_CVR_KEY,
            "pii_fail_closed_verified",
            True,
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz",
            "recoverable_tar_cvr",
            True,
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz",
            "recoverable_tar_cvr",
            True,
        ),
        (
            "companions-cache/eavs_big_harvests/w6_dreams/d6_voter_panel/"
            "sentinel_voter_churn_k11.parquet",
            "standard_raw",
            True,
        ),
    ],
)
def test_classify_raw_object_disposition_matrix(
    r2_key: str,
    expected_disposition: str,
    expected_allow_public: bool,
) -> None:
    disp = classify_raw_object_disposition(r2_key)
    assert disp.disposition == expected_disposition
    assert disp.allow_public_silver is expected_allow_public
    assert disp.reason


def test_cumberland_nj_2024_pii_guard_positive_and_planted_negative_controls() -> None:
    assert len(MISFILED_NJ_MD_CUMBERLAND_KEYS) == 3
    assert len(RECOVERABLE_TAR_CVR_KEYS) == 2

    receipt = verify_cumberland_nj_2024_pii_guard()
    assert receipt["r2_key"] == CUMBERLAND_NJ_2024_CVR_KEY
    assert receipt["disposition"] == "pii_fail_closed_verified"
    assert receipt["raw_non_cvr_license_gate_blocked"] is True
    assert receipt["raw_non_cvr_address_gate_blocked"] is True
    assert receipt["canonical_cvr_projection_col_count"] == 16
    assert receipt["canonical_cvr_projection_pii_clean"] is True
    assert tuple(receipt["canonical_cvr_projection_columns"]) == CVR_CANONICAL_COLUMNS

    # Planted negative control 1: if raw columns lack any blocked PII token, the guard fails closed
    # so a weak probe cannot falsely certify raw address blocking.
    with pytest.raises(ValueError, match="raw address/street columns were not blocked"):
        verify_cumberland_nj_2024_pii_guard(raw_non_cvr_columns=["county", "votes"])

    # Planted negative control 2: if a leaked address column sneaks into canonical projection,
    # the verifier fails closed immediately.
    with pytest.raises(ValueError, match="expected 16 canonical CVR columns"):
        verify_cumberland_nj_2024_pii_guard(
            canonical_columns=(*CVR_CANONICAL_COLUMNS, "street_address")
        )


def test_extended_raw_prefixes_reconcile_with_zero_drift() -> None:
    cases = [
        (
            "raw/dad_data_mirrors/abc123/silver_cvr_ballot_method_rollup.parquet",
            ("raw_dad_data_mirror", "dad_data_mirrors"),
            "open_academic_civic",
        ),
        (
            "raw/legiscan-gaits-pro-2007-2027/docs_shards/part01of03.tar.zst",
            ("raw_legiscan_gaits", "legiscan-gaits-pro-2007-2027"),
            PRIVATE_RESTRICTED_LICENSE,
        ),
        (
            "raw/census-cd-zcta-crosswalks-2026/tab20_cd11920_zcta520_natl.txt",
            ("raw_census_crosswalks", "census-cd-zcta-crosswalks-2026"),
            "public_domain_federal",
        ),
        (
            "raw/congress-legislators-term-dates-2026-10-05/crec-oaths.tsv",
            ("raw_congress_legislators", "congress-legislators-term-dates-2026-10-05"),
            "public_domain_federal",
        ),
        (
            "raw/eavs_marts_and_odcs_2026/odcs_catalog_snapshot_20261219.tar.zst",
            ("raw_eavs_marts_odcs", "eavs_marts_and_odcs_2026"),
            "open_academic_civic",
        ),
    ]

    blobs: dict[str, bytes] = {"README.md": b"# Raw Archive\n"}
    live_objects: list[R2ObjectInfo] = []
    _, r_md5, r_sz = _hashes(blobs["README.md"])
    live_objects.append(R2ObjectInfo(key="README.md", size=r_sz, etag=r_md5))

    for rk, expected_pair, expected_lic in cases:
        assert derive_category_and_source_group(rk) == expected_pair
        assert classify_extended_raw_license(rk) == expected_lic
        assert classify_license(rk) == expected_lic
        payload = f"payload-for-{rk}".encode("utf-8")
        _, md5_hex, sz = _hashes(payload)
        blobs[rk] = payload
        live_objects.append(R2ObjectInfo(key=rk, size=sz, etag=md5_hex))

    manifest, _, stats = reconcile_raw_archive(
        live_objects=live_objects,
        stream_fetcher=_make_stream_fetcher(blobs),
    )
    assert stats["missing_keys"] == 0
    assert stats["orphan_keys"] == 0
    assert manifest["summary"]["total_files"] == len(cases)
    by_key = {o["r2_key"]: o for o in manifest["objects"]}
    for rk, (exp_cat, exp_grp), exp_lic in cases:
        assert by_key[rk]["category"] == exp_cat
        assert by_key[rk]["source_group"] == exp_grp
        assert by_key[rk]["license_class"] == exp_lic
        assert by_key[rk]["disposition"] == "standard_raw"
    assert manifest["summary"]["cumberland_nj_2024_pii_guard"]["disposition"] == (
        "pii_fail_closed_verified"
    )
    assert_no_private_leaks(manifest, label="extended_manifest")


def test_etag_duplicate_groups_separate_mislabeled_collisions_from_canonical_dupes() -> None:
    cameron_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Cameron__Election_Data_Nov_2020.zip.part000"
    )
    riverside_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__riverside__Election_Data_Nov_2020_1.zip.part000"
    )
    fayette_key = "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2024_cvr.csv"
    forsyth_key = "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_forsyth_2024_cvr.csv"
    sf_a = "raw/fetched-tier-bc/tier25a_sf_cvr/ca/sf_2026_cvr.zip"
    sf_b = "raw/fetched-tier-bc/tier29b_sf_cvr/ca/sf_2026_cvr.zip"
    unique_key = "raw/dad_data_mirrors/abc123/unique.parquet"

    live = [
        R2ObjectInfo(key="README.md", size=10, etag="0" * 32),
        R2ObjectInfo(key="silver/v1/enr/x.parquet", size=100, etag="a" * 32),
        R2ObjectInfo(key=cameron_key, size=146_800_640, etag="1" * 32),
        R2ObjectInfo(key=riverside_key, size=146_800_640, etag="1" * 32),
        R2ObjectInfo(key=fayette_key, size=28_000_000, etag="2" * 32),
        R2ObjectInfo(key=forsyth_key, size=28_000_000, etag="2" * 32),
        R2ObjectInfo(key=sf_a, size=130_000_000, etag="3" * 32),
        R2ObjectInfo(key=sf_b, size=130_000_000, etag="3" * 32),
        R2ObjectInfo(key=unique_key, size=5000, etag="4" * 32),
    ]

    groups = compute_etag_duplicate_groups(
        live,
        manifest_keys=frozenset({cameron_key, riverside_key, sf_a}),
        lineage_keys=frozenset({sf_a}),
    )
    assert len(groups) == 3
    by_etag = {g["etag"]: g for g in groups}

    # TX Cameron == CA Riverside must be flagged as mislabeled_cross_county_collision.
    cam_grp = by_etag["1" * 32]
    assert cam_grp["group_kind"] == "mislabeled_cross_county_collision"
    assert cam_grp["redundant_bytes"] == 146_800_640
    assert cam_grp["referenced_in_raw_manifest_count"] == 2

    # GA Fayette == GA Forsyth must be flagged as mislabeled_cross_county_collision,
    # keeping ga_forsyth as canonical survivor (ga_fayette is oracle-mislabeled).
    ga_grp = by_etag["2" * 32]
    assert ga_grp["group_kind"] == "mislabeled_cross_county_collision"
    assert ga_grp["canonical_survivor"] == forsyth_key
    assert ga_grp["redundant_keys"] == [fayette_key]

    # SF tier25a vs tier29b (same state/county) is a confirmed_canonical_duplicate.
    sf_grp = by_etag["3" * 32]
    assert sf_grp["group_kind"] == "confirmed_canonical_duplicate"
    assert sf_grp["canonical_survivor"] == sf_a
    assert sf_grp["redundant_keys"] == [sf_b]
    assert sf_grp["referenced_in_silver_lineage_count"] == 1

    summary = build_etag_duplicate_summary(live)
    assert summary["total_duplicate_groups"] == 3
    assert summary["confirmed_canonical_duplicate_groups"] == 1
    assert summary["mislabeled_cross_county_collision_groups"] == 2
    assert summary["total_redundant_bytes"] == 146_800_640 + 28_000_000 + 130_000_000

    plan = build_r2_dedup_dryrun_plan(
        live_objects=live,
        existing_manifest={"objects": [{"r2_key": sf_a, "bytes": 130_000_000, "etag": "3" * 32}]},
        silver_lineage={
            "entries": {
                "silver/v1/cvr_canonical/sf.parquet": {"raw_r2_keys": [sf_a]},
            }
        },
    )
    assert plan["schema_version"] == DEDUP_PLAN_SCHEMA_VERSION
    assert plan["mode"] == "read_only_dry_run"
    assert plan["mutations_performed"] == 0
    assert plan["live_inventory"]["unrecognized_prefix_count"] == 0
    assert plan["manifest_drift"]["reconcilable_to_zero_drift"] is True
    assert plan["manifest_drift"]["missing_from_manifest_count"] == 6
    sf_plan_grp = next(g for g in plan["duplicate_groups"] if g["etag"] == "3" * 32)
    assert sf_plan_grp["referenced_in_silver_lineage_count"] == 1
    assert_no_private_leaks(plan, label="test_dedup_plan")
    json.dumps(plan)


def test_survivor_prefers_canonical_keeper_over_inner_duplicate_and_prefers_lineage() -> None:
    # Oracle KNOWN_MIRROR_INNER_DUPLICATES key sorts lexicographically BEFORE the canonical
    # keeper ("2022_primaries/" < "ca/"), so canonical keeper MUST win despite sort order.
    inner_dup = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "glenn__2022_Primary_CVR_Export_Glenn_2022.zip"
    )
    canonical_keeper = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__glenn__2022_Primary_CVR_Export_Glenn_2022.zip"
    )
    # Two clean keys where the lexicographically later key is actively referenced in lineage.
    unref_a = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/a_copy.zip"
    lineage_b = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/z_active_lineage.zip"

    live = [
        R2ObjectInfo(key=inner_dup, size=500_000, etag="a" * 32),
        R2ObjectInfo(key=canonical_keeper, size=500_000, etag="a" * 32),
        R2ObjectInfo(key=unref_a, size=250_000, etag="b" * 32),
        R2ObjectInfo(key=lineage_b, size=250_000, etag="b" * 32),
    ]
    groups = compute_etag_duplicate_groups(live, lineage_keys=frozenset({lineage_b}))
    by_etag = {g["etag"]: g for g in groups}

    assert by_etag["a" * 32]["canonical_survivor"] == canonical_keeper
    assert by_etag["a" * 32]["redundant_keys"] == [inner_dup]
    assert by_etag["b" * 32]["canonical_survivor"] == lineage_b
    assert by_etag["b" * 32]["redundant_keys"] == [unref_a]
    assert (
        classify_license("raw/legiscan-gaits-pro-2007-2027/docs_shards/part01of03.tar.zst")
        == PRIVATE_RESTRICTED_LICENSE
    )
