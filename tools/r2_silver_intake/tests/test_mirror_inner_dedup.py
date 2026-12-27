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
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/il/"
        "Clinton__03Nov2020_IL_General_Clinton_CVR-7-7-2022.xlsx"
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Eu_Claire__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR.xlsx"
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr_Clark_2024.zip",
    "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_glenn_2024_cvr.zip",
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
)


def test_proven_inner_duplicates_quarantined_via_oracle_and_registry() -> None:
    assert len(KNOWN_MISLABELED_MIRROR_KEYS) == 60
    assert len(KNOWN_MIRROR_INNER_DUPLICATES) == 20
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


def test_j04_grand_traverse_and_combined_state_dups_fail_closed_in_audit_and_enclave(
    tmp_path,
) -> None:
    import pandas as pd

    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.cli.normalize_r2_private_enclave import (
        _always_excluded_reason,
        select_private_enclave_targets,
    )
    from r2_silver_intake.cli.normalize_r2_silver import _is_hard_block_quarantine_reason
    from r2_silver_intake.intake.adapters.cvr_canonical import assert_cvr_source_allowed
    from r2_silver_intake.intake.oracle import (
        KNOWN_DUPLICATE_MIRROR_KEYS,
        KNOWN_ENCRYPTED_ARCHIVE_KEYS,
        KNOWN_OPAQUE_UUID_ENR_KEYS,
    )
    from r2_silver_intake.intake.overrides import IntakeOverride

    gt_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
        "pre2024__grand_traverse__Grand_Traverse_Nov_2020_Cast_Vote_Records_File.csv.gz"
    )
    pike_dup = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/il/"
        "Pike__03Nov2020_IL_General_Clinton_CVR-7-7-2022.xlsx"
    )
    orr1_dup = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Orr__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR_1_.xlsx"
    )
    orr3_dup = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Orr__Sue_McDonald_-_CastVoteRecord11032020_EC_ORR_3_.xlsx"
    )
    clark_dup = "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr.csv.gz"
    assert KNOWN_MISLABELED_MIRROR_KEYS[gt_key][:2] == (
        "MISLABELED_STATE_AND_CYCLE",
        "quarantine_mislabel",
    )
    for dup_key in (pike_dup, orr1_dup, orr3_dup, clark_dup):
        assert dup_key in KNOWN_MIRROR_INNER_DUPLICATES

    # 1. Fail closed in CVR gate, hard-block helpers, router, and private enclave selectors.
    for blocked in (gt_key, pike_dup, orr1_dup, orr3_dup, clark_dup):
        try:
            assert_cvr_source_allowed(blocked)
        except ValueError:
            pass
        else:  # pragma: no cover - defensive assertion
            raise AssertionError(f"Expected ValueError from assert_cvr_source_allowed({blocked})")

        row = {
            "r2_key": blocked,
            "route": "quarantine_pii_restricted",
            "license_class": "private_restricted",
            "stored_bytes": 1000,
        }
        excl = _always_excluded_reason(blocked, row, extra_quarantine={}, skip_keys=set())
        assert excl.startswith(("known_mislabeled:", "known_duplicate:")), (blocked, excl)

        excl_part = _always_excluded_reason(
            f"{blocked}.part000", row, extra_quarantine={}, skip_keys=set()
        )
        assert excl_part.startswith(("known_mislabeled:", "known_duplicate:")), (
            blocked,
            excl_part,
        )

        chunk_row = {**row, "r2_key": f"{blocked}.part000"}
        chunks, singles, excluded = select_private_enclave_targets([row, chunk_row])
        assert chunks == []
        assert singles == []
        assert len(excluded) == 2
        assert all(
            str(e["reason"]).startswith(("known_mislabeled:", "known_duplicate:")) for e in excluded
        )

    # Reason-only inner duplicate flag fails closed across enclave, CVR gate, silver, & router.
    assert (
        _always_excluded_reason(
            "raw/custom/unlisted.zip",
            {"quarantine_reason": "EXACT_INNER_DUPLICATE"},
            extra_quarantine={},
            skip_keys=set(),
        )
        == "quarantine_reason:EXACT_INNER_DUPLICATE"
    )
    assert _is_hard_block_quarantine_reason("EXACT_INNER_DUPLICATE") is True
    try:
        assert_cvr_source_allowed(
            "raw/custom/unlisted.csv", quarantine_reason="EXACT_INNER_DUPLICATE"
        )
    except ValueError:
        pass
    else:  # pragma: no cover - defensive assertion
        raise AssertionError("Expected ValueError for EXACT_INNER_DUPLICATE quarantine_reason")
    assert (
        route_probe_record(
            {
                "r2_key": "raw/custom/unlisted.csv",
                "detected_format": "csv",
                "quarantine_reason": "EXACT_INNER_DUPLICATE",
                "remap_active": True,
                "remap_route": "cvr_canonical",
            }
        )
        == "quarantine_mislabel"
    )

    # Synthetic remap_* overrides cannot bypass dup/inner-dup/encrypted/opaque-UUID gates.
    for gated_key in (
        pike_dup,
        clark_dup,
        next(iter(KNOWN_DUPLICATE_MIRROR_KEYS)),
        next(iter(KNOWN_ENCRYPTED_ARCHIVE_KEYS)),
        next(iter(KNOWN_OPAQUE_UUID_ENR_KEYS)),
    ):
        bypass_ov = IntakeOverride(
            match_r2_key=gated_key,
            remap_state="OH",
            remap_route="cvr_canonical",
            reason="attempt bypass",
        )
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(gated_key, overrides=(bypass_ov,))
        assert q_entry is not None, gated_key
        assert remap_dir is None, gated_key

    # 2. Gate-2 audit catches exact, .part000, and ::member leaks for BOTH public and private.
    leak_cases = (
        gt_key,
        pike_dup,
        orr1_dup,
        orr3_dup,
        clark_dup,
        f"{gt_key}.part000",
        f"{pike_dup}.part000",
        f"{pike_dup}::sheet1",
    )
    for vis in ("public", "private"):
        for idx, blocked in enumerate(leak_cases):
            sdir = tmp_path / f"audit_{vis}_{idx}" / "cvr_canonical"
            sdir.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"source_r2_key": [blocked], "votes": [1]}).to_parquet(
                sdir / "leaked.parquet", index=False
            )
            rep = audit_silver_directory(sdir.parent, sample_size=5, seed=42, visibility=vis)
            assert rep["verdict"] == "FAIL", (vis, blocked, rep)
            assert any(
                f["gate"] == "mislabel_or_manual_quarantine_leak" and blocked in f.get("keys", [])
                for f in rep["p0_failures"]
            ), (vis, blocked, rep["p0_failures"])


def test_glenn_ca_2024_triple_count_quarantined_keeper_allowed(tmp_path) -> None:
    import pandas as pd

    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
    from r2_silver_intake.intake.adapters.cvr_canonical import assert_cvr_source_allowed

    keeper = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_glenn_2024_cvr.zip"
    dup_zip = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_cvr_export_20250109.zip"
    dup_tar = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"

    assert keeper not in KNOWN_MIRROR_INNER_DUPLICATES
    assert lookup_mirror_quarantine_or_remap(keeper) == (None, None)
    assert_cvr_source_allowed(keeper)

    for dup in (dup_zip, dup_tar):
        assert dup in KNOWN_MIRROR_INNER_DUPLICATES
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(dup)
        assert q_entry is not None
        assert q_entry[:2] == ("EXACT_INNER_DUPLICATE", "quarantine_dedup_inner_hash")
        assert remap_dir is None
        try:
            assert_cvr_source_allowed(dup)
        except ValueError:
            pass
        else:  # pragma: no cover - defensive assertion
            raise AssertionError(f"Expected ValueError from assert_cvr_source_allowed({dup})")

    for vis in ("public", "private"):
        for idx, blocked in enumerate(
            (dup_zip, dup_tar, f"{dup_zip}.part000", f"{dup_tar}::CvrExport_0.json")
        ):
            sdir = tmp_path / f"glenn_audit_{vis}_{idx}" / "cvr_canonical"
            sdir.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"source_r2_key": [blocked], "votes": [1]}).to_parquet(
                sdir / "leaked.parquet", index=False
            )
            rep = audit_silver_directory(sdir.parent, sample_size=5, seed=42, visibility=vis)
            assert rep["verdict"] == "FAIL", (vis, blocked, rep)
            assert any(
                f["gate"] == "mislabel_or_manual_quarantine_leak" and blocked in f.get("keys", [])
                for f in rep["p0_failures"]
            ), (vis, blocked, rep["p0_failures"])

        keeper_dir = tmp_path / f"glenn_keeper_{vis}" / "cvr_canonical"
        keeper_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"source_r2_key": [keeper], "votes": [1]}).to_parquet(
            keeper_dir / "keeper.parquet", index=False
        )
        k_rep = audit_silver_directory(keeper_dir.parent, sample_size=5, seed=42, visibility=vis)
        assert not any(
            f["gate"] == "mislabel_or_manual_quarantine_leak" for f in k_rep["p0_failures"]
        ), (vis, k_rep["p0_failures"])
