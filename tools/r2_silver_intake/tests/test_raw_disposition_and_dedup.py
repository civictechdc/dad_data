"""Unit tests for raw disposition taxonomy, extended prefix reconciliation, and dedup planning."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from r2_silver_intake.cli import (
    R2ObjectInfo,
    StreamVerificationResult,
    assert_no_private_leaks,
    classify_license,
    derive_category_and_source_group,
    verify_etag_and_size,
)
from r2_silver_intake.cli.raw_collision_guard import (
    classify_duplicate_group,
    extract_key_identity,
)
from r2_silver_intake.cli.raw_disposition_taxonomy import (
    CUMBERLAND_NJ_2024_CVR_KEY,
    DEDUP_PLAN_SCHEMA_VERSION,
    MISFILED_NJ_MD_CUMBERLAND_KEYS,
    RECOVERABLE_TAR_CVR_KEYS,
    assert_manifest_pii_dispositions,
    build_etag_duplicate_summary,
    build_r2_dedup_dryrun_plan,
    classify_extended_raw_license,
    classify_raw_object_disposition,
    compute_etag_duplicate_groups,
    verify_cumberland_nj_2024_pii_guard,
)
from r2_silver_intake.cli.reconcile_raw_archive import reconcile_raw_archive, verify_reconciliation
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


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("raw/co/roster_pii.pdf", "ring1_enclave_permanent"),
        ("raw/co/voter_file.csv", "ring1_enclave_permanent"),
        ("raw/fetched-tier-bc/openstates_pgdump/archive", "permanent_rind_skip"),
        (min(MISFILED_NJ_MD_CUMBERLAND_KEYS), "quarantine_misfiled"),
        (CUMBERLAND_NJ_2024_CVR_KEY, "quarantine_unreviewed"),
        (min(RECOVERABLE_TAR_CVR_KEYS), "quarantine_unreviewed"),
    ],
)
def test_unchecked_binary_precedence(key: str, expected: str) -> None:
    entry = {"r2_key": key, "note": "pii=unchecked_binary"}
    disp = classify_raw_object_disposition(key, entry_metadata=entry)
    assert disp.disposition == expected
    assert not disp.allow_public_silver
    assert_manifest_pii_dispositions({"objects": [{**entry, "disposition": expected}]})
    positive = classify_raw_object_disposition(key, entry_metadata=entry, pii_markers=["PII"])
    assert positive.disposition == "ring1_enclave_permanent"


def test_duplicate_fetch_results_cannot_hide_review_holds(tmp_path: Path) -> None:
    key = "raw/fetched-tier-bc/tier1/report.bin"
    blobs = {key: b"test"}
    live = [R2ObjectInfo(key=key, size=4, etag=_hashes(blobs[key])[1])]
    uploaded = {"r2_key": key, "status": "uploaded", "note": "pii=clean"}
    unchecked = {"r2_key": key, "note": "pii=unchecked_binary"}
    positive = {"r2_key": key, "extra": {"pii_flagged": True}}
    for results, expected in (
        ([uploaded, unchecked], "quarantine_unreviewed"),
        ([unchecked, positive, uploaded], "ring1_enclave_permanent"),
    ):
        (tmp_path / "results.json").write_text(json.dumps(results), encoding="utf-8")
        manifest, _, _ = reconcile_raw_archive(
            live_objects=live, stream_fetcher=_make_stream_fetcher(blobs), scratch_dir=tmp_path
        )
        assert manifest["objects"][0]["disposition"] == expected


def test_reconcile_preserves_unreviewed_holds_and_stronger_evidence(tmp_path: Path) -> None:
    prefix = "raw/fetched-tier-bc/tier1/"
    held, old_hold, old_pii, new_pii = [prefix + name for name in ("a", "b", "c", "d")]
    blobs = {key: key.encode() for key in (held, old_hold, old_pii, new_pii)}
    live = [R2ObjectInfo(key=k, size=len(v), etag=_hashes(v)[1]) for k, v in blobs.items()]
    previous = [
        {"r2_key": held, "disposition": "standard_raw"},
        {"r2_key": old_hold, "pii_status": "unchecked_binary"},
        {"r2_key": old_pii, "disposition": "ring1_enclave_permanent"},
        {"r2_key": new_pii, "disposition": "quarantine_unreviewed"},
    ]
    items = {
        held: {"r2_key": held, "note": "pii=unchecked_binary"},
        old_pii: {"r2_key": old_pii, "note": "pii=unchecked_binary"},
        new_pii: {"r2_key": new_pii, "extra": {"pii_flagged": True}},
    }
    path, report = tmp_path / "manifest.json", tmp_path / "report.json"
    path.write_text(json.dumps({"objects": previous}), encoding="utf-8")
    report.write_text(json.dumps({"items": items}), encoding="utf-8")
    for source in (report, None):
        manifest, _, _ = reconcile_raw_archive(
            live_objects=live,
            stream_fetcher=_make_stream_fetcher(blobs),
            existing_manifest_path=path,
            existing_report_path=source,
        )
        entries = {obj["r2_key"]: obj for obj in manifest["objects"]}
        assert {k: obj["disposition"] for k, obj in entries.items()} == {
            held: "quarantine_unreviewed",
            old_hold: "quarantine_unreviewed",
            old_pii: "ring1_enclave_permanent",
            new_pii: "ring1_enclave_permanent",
        }
        plan = build_r2_dedup_dryrun_plan(live_objects=live, existing_manifest=manifest)
        for summary in (manifest["summary"], plan["disposition_summary"]):
            assert summary["by_disposition"]["quarantine_unreviewed"]["files"] == 2
        path.write_text(json.dumps(manifest), encoding="utf-8")
        entries[held]["disposition"] = "standard_raw"
        with pytest.raises(ValueError, match="quarantine_unreviewed"):
            verify_reconciliation(manifest=manifest, live_objects=live)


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
    assert cam_grp["collision_disposition"] == "quarantine_misfiled"
    assert cam_grp["mismatch_axes"] == ["county"]
    assert cam_grp["redundant_bytes"] == 146_800_640
    assert cam_grp["referenced_in_raw_manifest_count"] == 2

    # GA Fayette == GA Forsyth must be flagged as mislabeled_cross_county_collision,
    # keeping ga_forsyth as canonical survivor (ga_fayette is oracle-mislabeled).
    ga_grp = by_etag["2" * 32]
    assert ga_grp["group_kind"] == "mislabeled_cross_county_collision"
    assert ga_grp["collision_disposition"] == "quarantine_misfiled"
    assert ga_grp["mismatch_axes"] == ["county"]
    assert ga_grp["canonical_survivor"] == forsyth_key
    assert ga_grp["redundant_keys"] == [fayette_key]

    # SF tier25a vs tier29b (same state/county) is a confirmed_canonical_duplicate.
    sf_grp = by_etag["3" * 32]
    assert sf_grp["group_kind"] == "confirmed_canonical_duplicate"
    assert sf_grp["collision_disposition"] == "canonical_duplicate_candidate"
    assert sf_grp["mismatch_axes"] == []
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


def test_cross_axis_collision_guard_county_election_party_and_metadata() -> None:
    # 1. County/state mismatch (incl. db_WA_2 vs md_dropbox and p26_CT_alt vs state_admin vt_va).
    county_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/tier14_greedy_wave5/db_WA_2/846ed1_2026_General_Drop_Box_Locations.pdf",
            "raw/tier-bc-harvests/w3_pdf_extract/raw/companions_local/pdf_extract/md_dropbox/2026_General_Drop_Box_Locations.pdf",
        ]
    )
    assert county_cls.group_kind == "mislabeled_cross_county_collision"
    assert county_cls.collision_disposition == "quarantine_misfiled"
    assert county_cls.mismatch_axes == ("county",)

    ct_vt_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/tier14_greedy_wave5/p26_CT_alt/58ec07_2026_general_election_constitutional_amendment_questions_results.xlsx",
            "raw/tier-bc-harvests/w3_direct_em/raw/companions/state_admin/vt_va/vt_2026_town_results.xlsx",
        ]
    )
    assert ct_vt_cls.group_kind == "mislabeled_cross_county_collision"
    assert ct_vt_cls.mismatch_axes == ("county",)

    # 2. Election-date/type mismatch: Kerr TX Nov_2021 vs 2022_RUNOFF, 2024g vs 2024p,
    #    and Douglas NV general/ vs primary/ path segments.
    kerr_a = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Kerr__Nov_2021.zip"
    kerr_b = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Kerr__2022_RUNOFF_PART_2_.zip"
    kerr_cls = classify_duplicate_group([kerr_a, kerr_b])
    assert kerr_cls.group_kind == "mislabeled_cross_county_collision"
    assert kerr_cls.collision_disposition == "quarantine_misfiled"
    assert kerr_cls.mismatch_axes == ("election",)

    compact_el_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/tier4_serp_tx/tx_travis_2024g_summary.csv",
            "raw/fetched-tier-bc/tier4_serp_tx/tx_travis_2024p_summary.csv",
        ]
    )
    assert compact_el_cls.group_kind == "mislabeled_cross_county_collision"
    assert compact_el_cls.mismatch_axes == ("election",)

    douglas_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/nv_2026_cvrs/general/douglas/CVR_Export_20261111111312_1_.csv",
            "raw/fetched-tier-bc/nv_2026_cvrs/primary/douglas/CVR_Export_20261111111312_1_1_.csv",
            "raw/dad_data_mirrors/" + "a" * 64 + "/nv_ballots_by_county_douglas.bin",
        ]
    )
    assert douglas_cls.group_kind == "mislabeled_cross_county_collision"
    assert douglas_cls.mismatch_axes == ("election",)

    # 3. Party mismatch: Brazoria TX rep vs dem, plus full words republican vs democratic.
    braz_rep = (
        "raw/fetched-tier-bc/tier12_chrome_beta/tx_brazoria/brazoria_2026r_rep_reconcil_poll.pdf"
    )
    braz_dem = (
        "raw/fetched-tier-bc/tier12_chrome_beta/tx_brazoria/brazoria_2026r_dem_reconcil_poll.pdf"
    )
    braz_cls = classify_duplicate_group([braz_rep, braz_dem])
    assert braz_cls.group_kind == "mislabeled_cross_county_collision"
    assert braz_cls.collision_disposition == "quarantine_misfiled"
    assert braz_cls.mismatch_axes == ("party",)

    full_party_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/tier4_serp_tx/tx_harris_2026_republican_primary.pdf",
            "raw/fetched-tier-bc/tier4_serp_tx/tx_harris_2026_democratic_primary.pdf",
        ]
    )
    assert full_party_cls.group_kind == "mislabeled_cross_county_collision"
    assert full_party_cls.mismatch_axes == ("party",)

    # 4. Protected distinct metadata: FEC header dictionaries & per-state .odcs.json sidecars.
    hdr_a = (
        "raw/fetched-tier-bc/tier24a_offyear_law_fec/fec_2026_bulk/"
        "data_dictionaries/indiv_header_file.csv"
    )
    hdr_b = (
        "raw/fetched-tier-bc/tier24a_offyear_law_fec/fec_2026_bulk/"
        "data_dictionaries/oth_header_file.csv"
    )
    hdr_cls = classify_duplicate_group([hdr_a, hdr_b])
    assert hdr_cls.group_kind == "protected_distinct_metadata"
    assert hdr_cls.collision_disposition == "retain_distinct_metadata"

    odcs_a = (
        "raw/tier-bc-harvests/w7_zero_reinvention/w7b_precinct_rdh/"
        "precinct_2026_rdh/state=FL.parquet.odcs.json"
    )
    odcs_b = (
        "raw/tier-bc-harvests/w7_zero_reinvention/w7b_precinct_rdh/"
        "precinct_2026_rdh/state=MD.parquet.odcs.json"
    )
    odcs_cls = classify_duplicate_group([odcs_a, odcs_b])
    assert odcs_cls.group_kind == "protected_distinct_metadata"
    assert odcs_cls.collision_disposition == "retain_distinct_sidecar"

    # 5. True canonical duplicate across mirror/harvest prefixes (2026p == 2026_08_primary).
    wi_a = "raw/fetched-tier-bc/tier12_chrome_beta/wi/wi_2026p_ward_by_ward.xlsx"
    wi_b = (
        "raw/fetched-tier-bc/tier26a_cloud_unicorns/wi_2025_2026_wards/"
        "wi_2026_08_primary_ward_by_ward.xlsx"
    )
    wi_cls = classify_duplicate_group([wi_a, wi_b])
    assert wi_cls.group_kind == "confirmed_canonical_duplicate"
    assert wi_cls.collision_disposition == "canonical_duplicate_candidate"
    assert wi_cls.mismatch_axes == ()

    # Token boundary & date-parsing negative controls.
    assert (
        extract_key_identity("raw/fetched-tier-bc/tier4_serp_tx/tx_2024_report.pdf").parties == ()
    )
    assert extract_key_identity(
        "raw/fetched-tier-bc/tier4_serp_tx/May_20_2026_results.csv"
    ).election_years == ("2026",)
    assert extract_key_identity(
        "raw/fetched-tier-bc/w2_equity_api/data_2008_2024/Turnout_2024G_v0.4.csv"
    ).election_years == ("2024",)

    # End-to-end reconciliation manifest summary propagates cross-axis + metadata counts.
    blobs: dict[str, bytes] = {
        kerr_a: b"kerr-bytes",
        kerr_b: b"kerr-bytes",
        braz_rep: b"braz-bytes",
        braz_dem: b"braz-bytes",
        hdr_a: b"hdr-bytes",
        hdr_b: b"hdr-bytes",
        odcs_a: b"{}",
        odcs_b: b"{}",
        wi_a: b"wi-bytes",
        wi_b: b"wi-bytes",
    }
    live = [R2ObjectInfo(key=k, size=len(v), etag=_hashes(v)[1]) for k, v in blobs.items()]
    manifest, _, stats = reconcile_raw_archive(
        live_objects=live,
        stream_fetcher=_make_stream_fetcher(blobs),
    )
    assert stats["missing_keys"] == 0
    ds = manifest["summary"]["etag_duplicate_summary"]
    assert ds["total_duplicate_groups"] == 5
    assert ds["confirmed_canonical_duplicate_groups"] == 1
    assert ds["mislabeled_cross_county_collision_groups"] == 2
    assert ds["cross_axis_collision_groups_by_axis"] == {
        "county": 0,
        "election": 1,
        "party": 1,
    }
    assert ds["protected_distinct_metadata_groups"] == 2
    assert_no_private_leaks(manifest, label="cross_axis_manifest")


def test_cross_axis_review_regressions_p1_and_p2() -> None:
    # P1 #1: Separated election-type abbreviations & CamelCase boundaries.
    for pair in (
        (
            "raw/fetched-tier-bc/tier24a_offyear_law_fec/fl_specials/2025-pri_sd-11-hd-90.zip",
            "raw/fetched-tier-bc/tier24a_offyear_law_fec/fl_specials/2025-gen_sd-11-hd-90.zip",
        ),
        (
            "raw/fetched-tier-bc/tier29e_final_pickups/nh/nh_2026_ge_ballots_cast.xlsx",
            "raw/fetched-tier-bc/tier29e_final_pickups/nh/nh_2026_pri_ballots_cast.xlsx",
        ),
        (
            "raw/fetched-tier-bc/tier2_al/2024GeneralElectionTotalBallotsCast.pdf",
            "raw/fetched-tier-bc/tier2_al/2024PrimaryElectionTotalBallotsCast.pdf",
        ),
    ):
        cls = classify_duplicate_group(pair)
        assert cls.group_kind == "mislabeled_cross_county_collision", pair
        assert cls.collision_disposition == "quarantine_misfiled"
        assert cls.mismatch_axes == ("election",), pair

    # P1 #2: Repeated-year prefix (2021_2021-...) preserves the single year instead of scrubbing.
    mpls_cls = classify_duplicate_group(
        [
            "raw/tier-bc-harvests/w5_expansion/minneapolis/2021_2021-Ward-1-Cast-Vote-Record.csv",
            "raw/fetched-tier-bc/minneapolis_official_cvr/2025/2025-Ward-1-Cast-Vote-Record.csv",
        ]
    )
    assert mpls_cls.group_kind == "mislabeled_cross_county_collision"
    assert mpls_cls.mismatch_axes == ("election",)

    # P1 #3: oracle mislabels, non-header extras, and cross-state conflicts bypass metadata shield.
    odcs_a = "raw/tier-bc-harvests/precinct_2026_rdh/state=FL.parquet.odcs.json"
    odcs_b = "raw/tier-bc-harvests/precinct_2026_rdh/state=MD.parquet.odcs.json"
    odcs_oracle = classify_duplicate_group([odcs_a, odcs_b], oracle_mislabeled_keys=[odcs_a])
    assert odcs_oracle.group_kind == "mislabeled_cross_county_collision"
    assert odcs_oracle.collision_disposition == "quarantine_misfiled"

    hdr_oracle = classify_duplicate_group(
        ["raw/fec/indiv_header_file.csv", "raw/fec/oth_header_file.csv"],
        oracle_mislabeled_keys=["raw/fec/oth_header_file.csv"],
    )
    assert hdr_oracle.group_kind == "mislabeled_cross_county_collision"

    hdr_mixed = classify_duplicate_group(
        [
            "raw/fec/indiv_header_file.csv",
            "raw/fec/oth_header_file.csv",
            "raw/fec/junk_duplicate.csv",
        ]
    )
    assert hdr_mixed.group_kind != "protected_distinct_metadata"

    hdr_cross_state = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/tier4_serp_ga/indiv_header_file.csv",
            "raw/fetched-tier-bc/tier4_serp_tx/oth_header_file.csv",
        ]
    )
    assert hdr_cross_state.group_kind == "mislabeled_cross_county_collision"
    assert hdr_cross_state.mismatch_axes == ("county",)

    # P2 #4: Non-county descriptors (ckan vs ssvr) do not trigger false county conflicts.
    tx_meta_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/wave_c/tx_tlc_gis/tx_ckan_2024_general.json",
            "raw/fetched-tier-bc/wave_c/tx_tlc_gis/tx_ssvr_2024_general.json",
        ]
    )
    assert tx_meta_cls.group_kind == "confirmed_canonical_duplicate"

    # P2 #5: Comma dates, month-day-word stems, and numeric codes with an existing 4-digit year.
    comma_id = extract_key_identity("raw/fetched-tier-bc/tier4_serp_tx/May_20,_2026_results.csv")
    assert comma_id.election_years == ("2026",)
    assert comma_id.election_months == ("05",)
    mdw_id = extract_key_identity("raw/fetched-tier-bc/tier4_serp_tx/Mar_03_primary_2026.csv")
    assert mdw_id.election_years == ("2026",)
    assert mdw_id.election_types == ("primary",)
    code_id = extract_key_identity("raw/fetched-tier-bc/tier4_serp_tx/tx_2024_precinct_12r.csv")
    assert code_id.election_years == ("2024",)
    assert code_id.election_types == ()

    # P2 #6: Directory-encoded election years/types when leaf filename omits them.
    nv_dir_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/nv_2024_cvrs/general/douglas/CVR_Export.csv",
            "raw/fetched-tier-bc/nv_2026_cvrs/general/douglas/CVR_Export.csv",
        ]
    )
    assert nv_dir_cls.group_kind == "mislabeled_cross_county_collision"
    assert nv_dir_cls.mismatch_axes == ("election",)
    mir_dir_cls = classify_duplicate_group(
        [
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/adams.zip",
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_general/oh/adams.zip",
        ]
    )
    assert mir_dir_cls.group_kind == "mislabeled_cross_county_collision"
    assert mir_dir_cls.mismatch_axes == ("election",)

    # P2 #7: Underscores in header dictionary prefixes.
    us_hdr_cls = classify_duplicate_group(
        ["raw/fec/fec_indiv_header_file.csv", "raw/fec/fec_oth_header_file.csv"]
    )
    assert us_hdr_cls.group_kind == "protected_distinct_metadata"
