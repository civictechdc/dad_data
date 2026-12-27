"""Unit tests for Wave 6 votedatabase_cvr_mirror inner-member duplicate quarantine."""

from __future__ import annotations

from r2_silver_intake.intake.oracle import (
    KNOWN_MIRROR_INNER_DUPLICATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    MirrorFileInput,
    evaluate_mirror_batch,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.registry import route_probe_record

CANONICAL_KEEPERS: tuple[str, ...] = (
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__hardin__Hardin_2019_to_2022_CVR.zip",
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__wyandot__Wyandot_OH_Nov2020_Nov2021_May2022.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__vanwert__VanWert_OH_Nov2020_Nov2021_May2022_CVR.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__san_luis_obispo__San_Luis_Obispo_CVR_s_2020_and_June_2022.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__glenn__2022_Primary_CVR_Export_Glenn_2022.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__glenn__Glenn_CVR_Export_20220518140049.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__alger__2022_august_primary__CVR_Export_20220817152738.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__charlevoix__CVR_Export_20220316153101.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__oceana__CVR_Export_20220831120027.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__wayne__CVR_Export_20220419122825.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__manistee__CVR_Export_20220826160046.zip"
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Green__CVR_Export_20220830100818.zip",
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/nv/"
        "Nevada_Douglas_County_Primary_2022_CVR_Export_FIRST_20220816154915.zip"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__adams__Adams_OH_CVR_Export_20220908094818.zip"
    ),
)

NON_QUARANTINED_KEYS: tuple[str, ...] = (
    # DISTINCT_CONTENT: cross-format CSV vs multi-part XLSX
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/pre2024__brevard__BrevardCVR.zip",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/pre2024__brevard__Files_Brevard.zip",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/pre2024__collier__CollierCVR.zip",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/pre2024__collier__Collier_2020_General_-_CVR.zip",
    # DISTINCT_CONTENT: superset archive with extra scanner inventory CSV
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__douglas__Douglas.zip",
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/"
        "pre2024__douglas__Attachments-Douglas_County_Oregon_CVR_supporting_docs.zip"
    ),
    # UNRESOLVED: trailing commas on header line 1 + live jurisdiction_name difference
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr.csv.gz",
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr_Clark_2024.zip",
)


def test_proven_inner_duplicates_quarantined_via_oracle_and_registry() -> None:
    assert len(KNOWN_MISLABELED_MIRROR_KEYS) == 59
    assert len(KNOWN_MIRROR_INNER_DUPLICATES) == 14
    assert not (set(KNOWN_MIRROR_INNER_DUPLICATES) & set(CANONICAL_KEEPERS))

    for rk, (verdict, action, note) in KNOWN_MIRROR_INNER_DUPLICATES.items():
        assert verdict == "EXACT_INNER_DUPLICATE"
        assert action == "quarantine_dedup_inner_hash"
        assert "canonical keeper" in note

        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        assert q_entry == (verdict, action, note)
        assert remap_dir is None

        route = route_probe_record(
            {
                "r2_key": rk,
                "detected_format": "csv",
                "quarantine_reason": verdict,
            }
        )
        assert route == "quarantine_mislabel"

        # Verify both remap modes fail closed on the duplicate copy.
        for apply_remaps in (False, True):
            res = evaluate_mirror_batch(
                [MirrorFileInput(r2_key=rk, state_folder="OH", expected_year="2022")],
                apply_remap_overrides=apply_remaps,
            )
            assert len(res) == 1
            assert res[0].verdict == "EXACT_INNER_DUPLICATE"
            assert res[0].quarantine_action == "quarantine_dedup_inner_hash"
            assert res[0].admissible_for_l1 is False


def test_canonical_keepers_and_distinct_or_unresolved_pairs_stay_admissible() -> None:
    for rk in (*CANONICAL_KEEPERS, *NON_QUARANTINED_KEYS):
        assert rk not in KNOWN_MIRROR_INNER_DUPLICATES
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        assert q_entry is None, f"Unexpected quarantine on {rk}: {q_entry}"
        assert remap_dir is None

        route = route_probe_record(
            {
                "r2_key": rk,
                "detected_format": "csv",
                "quarantine_reason": "",
            }
        )
        assert route != "quarantine_mislabel"

        res = evaluate_mirror_batch([MirrorFileInput(r2_key=rk)])
        assert len(res) == 1
        assert res[0].admissible_for_l1 is True
        assert res[0].verdict != "EXACT_INNER_DUPLICATE"


def test_part_suffix_fallback_quarantines_duplicate_but_not_keeper() -> None:
    dup_part = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
        "Harden_CVRs_2019_to_2022.zip.part000"
    )
    q_dup, _ = lookup_mirror_quarantine_or_remap(dup_part)
    assert q_dup is not None
    assert q_dup[0] == "EXACT_INNER_DUPLICATE"

    keeper_part = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
        "pre2024__hardin__Hardin_2019_to_2022_CVR.zip.part000"
    )
    q_keeper, _ = lookup_mirror_quarantine_or_remap(keeper_part)
    assert q_keeper is None
