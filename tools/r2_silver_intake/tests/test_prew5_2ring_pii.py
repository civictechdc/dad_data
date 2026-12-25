"""PreW5-A tests for 2-Ring PII unification (BLOCKER-1)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from r2_silver_intake.cli import classify_license
from r2_silver_intake.cli.normalize_r2_archives import build_parser as build_archives_parser
from r2_silver_intake.cli.normalize_r2_archives import is_archive_row_admissible
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    build_parser as build_json_rescues_parser,
)
from r2_silver_intake.cli.normalize_r2_json_and_rescues import run_phase_b_pii_rescues
from r2_silver_intake.cli.normalize_r2_private_enclave import (
    _is_private_enclave_row,
    select_private_enclave_targets,
)
from r2_silver_intake.cli.normalize_r2_private_enclave import build_parser as build_enclave_parser
from r2_silver_intake.cli.normalize_r2_silver import _is_row_admissible
from r2_silver_intake.cli.normalize_r2_silver import build_parser as build_silver_parser
from r2_silver_intake.intake.adapters.cvr_canonical import assert_cvr_source_allowed
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    classify_pii_columns,
    evaluate_ring_routing,
    has_individual_pii,
    is_license_restricted,
)
from r2_silver_intake.intake.registry import route_probe_record

_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "r2_silver_intake"

_OWNED_HYGIENE_MODULES: tuple[str, ...] = (
    "intake/registry.py",
    "intake/adapters/cvr_canonical.py",
    "cli/__init__.py",
    "cli/normalize_r2_silver.py",
    "cli/normalize_r2_archives.py",
    "cli/normalize_r2_json_and_rescues.py",
    "cli/normalize_r2_private_enclave.py",
    "cli/build_raw_invalid_inventory.py",
)


def test_is_license_restricted_canonical_predicate() -> None:
    assert is_license_restricted(PRIVATE_RESTRICTED_LICENSE) is True
    assert is_license_restricted(f"  {PRIVATE_RESTRICTED_LICENSE.upper()}  ") is True
    assert is_license_restricted("open_academic_civic") is False
    assert is_license_restricted("public_domain_state") is False
    assert is_license_restricted("") is False
    assert is_license_restricted(None) is False
    assert classify_license("raw/fetched-tier-bc/st_nc_results/precinct.csv") == (
        PRIVATE_RESTRICTED_LICENSE
    )


def test_zero_pii_restricted_license_2ring_routing() -> None:
    cols = ["county", "precinct", "contest", "votes"]
    r2_key = "raw/fetched-tier-bc/st_fl_precinct/2024_results.csv"

    # classify_pii_columns defaults to enforce_license_gate=True (backwards-compatible)
    cls_strict = classify_pii_columns(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
    )
    assert cls_strict["admissible"] is False
    assert cls_strict["license_restricted"] is True
    assert cls_strict["reason"] == f"blocked_license:{PRIVATE_RESTRICTED_LICENSE}"

    # classify_pii_columns with enforce_license_gate=False admits zero-PII restricted-license
    cls_pure = classify_pii_columns(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert cls_pure["admissible"] is True
    assert cls_pure["license_restricted"] is True
    assert cls_pure["real_pii_cols"] == []

    # has_individual_pii defaults to enforce_license_gate=False (pure PII truth)
    pii_default = has_individual_pii(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
    )
    assert pii_default["has_pii"] is False
    assert pii_default["license_restricted"] is True
    assert pii_default["reason"] == "clean"

    pii_strict = has_individual_pii(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=True,
    )
    assert pii_strict["has_pii"] is True
    assert pii_strict["license_restricted"] is True
    assert PRIVATE_RESTRICTED_LICENSE in pii_strict["reason"]

    # evaluate_ring_routing -> ring0_public by default, ring_p_private when license gate enforced
    ring_public = evaluate_ring_routing(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
    )
    assert ring_public == {
        "ring": "ring0_public",
        "admissible_public": True,
        "license_restricted": True,
        "has_pii": False,
        "reason": "clean",
        "pii_columns": [],
        "ssn_columns": [],
    }

    ring_private = evaluate_ring_routing(
        cols,
        r2_key=r2_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=True,
    )
    assert ring_private["ring"] == "ring_p_private"
    assert ring_private["admissible_public"] is False
    assert ring_private["license_restricted"] is True
    assert ring_private["has_pii"] is True

    # Non-voter_aggregate grain with grain-allowed columns also passes pure-PII Ring-0
    fac_ring = evaluate_ring_routing(
        ["county", "facility_name", "facility_address"],
        r2_key="raw/fetched-tier-bc/st_fl_precinct/polling_places.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        entity_grain="public_facility",
    )
    assert fac_ring["ring"] == "ring0_public"
    assert fac_ring["admissible_public"] is True
    assert fac_ring["license_restricted"] is True


@pytest.mark.parametrize(
    "entity_grain",
    ["voter_aggregate", "public_facility", "election_office", "public_official"],
)
def test_voter_rosters_fail_closed_across_all_grains_and_paths(entity_grain: Any) -> None:
    # tx_gillespie roster with vuid + bare name must ALWAYS route to ring_p_private even under
    # enforce_license_gate=False and even on polling/candidate/precinct-looking paths.
    for r2_key in (
        "raw/fetched-tier-bc/tier5_county_tx/tx_gillespie_2024.csv",
        "raw/fetched-tier-bc/tier5_county_tx/tx_gillespie_precinct_polling.csv",
        "raw/fetched-tier-bc/tier5_county_tx/tx_gillespie_candidates.csv",
    ):
        res = evaluate_ring_routing(
            ["vuid", "name", "precinct", "ballot_style"],
            r2_key=r2_key,
            license_class=PRIVATE_RESTRICTED_LICENSE,
            entity_grain=entity_grain,
            enforce_license_gate=False,
        )
        assert res["ring"] == "ring_p_private"
        assert res["admissible_public"] is False
        assert res["has_pii"] is True
        assert res["license_restricted"] is True
        assert "vuid" in res["pii_columns"]
        assert "name" in res["pii_columns"]


def test_tx_dallas_ssn_hard_paths_and_allowlist_key_fail_closed() -> None:
    # tx_dallas with vuid
    dallas = evaluate_ring_routing(
        ["county", "vuid", "precinct"],
        r2_key="raw/fetched-tier-bc/tier5_county_tx/tx_dallas_2024.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert dallas["ring"] == "ring_p_private"
    assert dallas["admissible_public"] is False
    assert "vuid" in dallas["pii_columns"]

    # SSN values in sample rows with clean columns
    ssn_res = evaluate_ring_routing(
        ["county", "notes", "votes"],
        sample_rows=[{"county": "Travis", "notes": "Ref 123-45-6789 verified", "votes": 12}],
        r2_key="raw/fetched-tier-bc/st_fl_precinct/summary.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert ssn_res["ring"] == "ring_p_private"
    assert ssn_res["admissible_public"] is False
    assert ssn_res["has_pii"] is True
    assert ssn_res["ssn_columns"] == ["notes"]

    # Hard voter/donor/provisional path blocks fail closed even with clean columns
    for blocked_key in (
        "raw/tx/voter_roll_2024.csv",
        "raw/ny/ny_socrata_contributions_2024.csv",
        "raw/nc/provisional_20241105.txt",
    ):
        path_res = evaluate_ring_routing(
            ["county", "total_votes"],
            r2_key=blocked_key,
            license_class=PRIVATE_RESTRICTED_LICENSE,
            enforce_license_gate=False,
        )
        assert path_res["ring"] == "ring_p_private", blocked_key
        assert path_res["admissible_public"] is False, blocked_key
        assert path_res["reason"].startswith("blocked_path:"), path_res

    # allowlist_key prevents parent candidate tarball from rescuing a voter member
    tar_member = evaluate_ring_routing(
        ["first_name", "last_name", "county"],
        r2_key="raw/wy/wy_candidates_bundle.tar.gz",
        allowlist_key="tx_gillespie_roster.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert tar_member["ring"] == "ring_p_private"
    assert tar_member["admissible_public"] is False
    assert set(tar_member["pii_columns"]) >= {"first_name", "last_name"}


def test_zero_raw_private_license_literals_in_owned_modules() -> None:
    forbidden = PRIVATE_RESTRICTED_LICENSE

    # Confirm pii_policy.py is the single owner defining the constant.
    policy_src = (_PACKAGE_ROOT / "intake" / "pii_policy.py").read_text(encoding="utf-8")
    assert f'PRIVATE_RESTRICTED_LICENSE = "{forbidden}"' in policy_src

    for rel_path in _OWNED_HYGIENE_MODULES:
        mod_path = _PACKAGE_ROOT / rel_path
        src = mod_path.read_text(encoding="utf-8")

        # Raw text check (catches comments, docstrings, and code).
        assert forbidden not in src, f"Raw literal {forbidden!r} found in {rel_path}"

        # AST constant check (catches any string literal node).
        tree = ast.parse(src, filename=str(mod_path))
        string_hits = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and forbidden in node.value
        ]
        assert not string_hits, f"AST literal hits in {rel_path} at lines {string_hits}"


def test_cli_and_registry_enforce_license_gate_plumbing(tmp_path: Path) -> None:
    # 1. Registry routing
    rec_clean_restricted: dict[str, object] = {
        "r2_key": "raw/fetched-tier-bc/st_fl_precinct/2024_results.csv",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "detected_format": "csv",
        "quarantine_reason": "",
        "has_pii_columns": False,
    }
    assert route_probe_record(rec_clean_restricted) == "quarantine_pii_restricted"
    assert route_probe_record(rec_clean_restricted, enforce_license_gate=False) == "tabular"

    rec_pii_restricted = dict(rec_clean_restricted, has_pii_columns=True)
    assert (
        route_probe_record(rec_pii_restricted, enforce_license_gate=False)
        == "quarantine_pii_restricted"
    )

    # 2. CVR gate
    with pytest.raises(ValueError, match="PII-restricted CVR"):
        assert_cvr_source_allowed(
            "raw/cvr/county_cvr.csv",
            license_class=PRIVATE_RESTRICTED_LICENSE,
        )
    assert_cvr_source_allowed(
        "raw/cvr/county_cvr.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    with pytest.raises(ValueError, match="quarantined CVR"):
        assert_cvr_source_allowed(
            "raw/cvr/county_cvr.csv",
            license_class=PRIVATE_RESTRICTED_LICENSE,
            quarantine_reason="pii_voter_roll",
            enforce_license_gate=False,
        )

    # 3. normalize_r2_silver helper & CLI parser flag
    silver_row: dict[str, Any] = {
        "r2_key": "raw/fetched-tier-bc/st_fl_precinct/2024_results.csv",
        "route": "tabular",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "quarantine_reason": "",
    }
    assert _is_row_admissible(silver_row, {}) == (False, PRIVATE_RESTRICTED_LICENSE)
    assert _is_row_admissible(silver_row, {}, enforce_license_gate=False) == (True, "")
    assert (
        _is_row_admissible(
            dict(silver_row, route="quarantine_pii_restricted"),
            {},
            enforce_license_gate=False,
        )[0]
        is False
    )

    silver_default_args = build_silver_parser().parse_args(
        ["--schema-catalog", "cat.parquet", "--stage-dir", str(tmp_path)]
    )
    assert silver_default_args.allow_license_restricted_zero_pii is False
    silver_pure_args = build_silver_parser().parse_args(
        [
            "--schema-catalog",
            "cat.parquet",
            "--stage-dir",
            str(tmp_path),
            "--allow-license-restricted-zero-pii",
        ]
    )
    assert silver_pure_args.allow_license_restricted_zero_pii is True

    # 4. normalize_r2_archives helper & CLI parser flag
    arch_row: dict[str, Any] = {
        "r2_key": "raw/fetched-tier-bc/st_fl_precinct/results.zip",
        "route": "unmapped",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "quarantine_reason": "",
        "stored_bytes": 1024,
    }
    assert is_archive_row_admissible(arch_row, extra_quarantine={}, max_bytes=10_000) == (
        False,
        PRIVATE_RESTRICTED_LICENSE,
    )
    assert is_archive_row_admissible(
        arch_row,
        extra_quarantine={},
        max_bytes=10_000,
        enforce_license_gate=False,
    ) == (True, "")
    arch_args = build_archives_parser().parse_args(
        [
            "--schema-catalog",
            "cat.parquet",
            "--stage-dir",
            str(tmp_path),
            "--allow-license-restricted-zero-pii",
        ]
    )
    assert arch_args.allow_license_restricted_zero_pii is True

    # 5. normalize_r2_json_and_rescues CLI parser & Phase B enforce_license_gate
    jr_args = build_json_rescues_parser().parse_args(
        [
            "--schema-catalog",
            "cat.parquet",
            "--stage-dir",
            str(tmp_path),
            "--allow-license-restricted-zero-pii",
        ]
    )
    assert jr_args.allow_license_restricted_zero_pii is True

    gillespie_row: dict[str, Any] = {
        "r2_key": "raw/fetched-tier-bc/tier5_county_tx/tx_gillespie_2024.csv",
        "sha256": "a" * 64,
        "source_group": "tier5_county_tx",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "route": "quarantine_pii_restricted",
        "quarantine_reason": "",
        "detected_format": "csv",
        "stored_bytes": 512,
        "columns_json": json.dumps(["vuid", "name", "precinct"]),
    }
    rep_strict = run_phase_b_pii_rescues(
        [gillespie_row],
        client=None,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=10_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
        enforce_license_gate=True,
    )
    assert rep_strict["still_quarantined_pii"][0]["reason"] == (
        f"blocked_license:{PRIVATE_RESTRICTED_LICENSE}"
    )

    rep_pure = run_phase_b_pii_rescues(
        [gillespie_row],
        client=None,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=10_000,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
        enforce_license_gate=False,
    )
    assert rep_pure["still_quarantined_pii"][0]["reason"] == "blocked_pii_columns:vuid"
    assert "vuid" in rep_pure["still_quarantined_pii"][0]["real_pii_cols"]

    # 6. normalize_r2_private_enclave helper, target selector & CLI parser flag
    clean_priv_row: dict[str, Any] = {
        "r2_key": "raw/fetched-tier-bc/st_fl_precinct/2024_results.csv",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "route": "quarantine_pii_restricted",
        "source_group": "st_fl_precinct",
        "quarantine_reason": "",
        "columns_json": json.dumps(["county", "precinct", "votes"]),
    }
    assert _is_private_enclave_row(clean_priv_row) == (True, PRIVATE_RESTRICTED_LICENSE)
    assert _is_private_enclave_row(clean_priv_row, enforce_license_gate=False) == (
        False,
        "already_rescued_in_public_silver",
    )

    sel_gillespie, rsn_gillespie = _is_private_enclave_row(
        gillespie_row, enforce_license_gate=False
    )
    assert sel_gillespie is True
    assert "blocked_pii_columns:vuid" in rsn_gillespie

    _, singles_strict, _ = select_private_enclave_targets(
        [clean_priv_row, gillespie_row], enforce_license_gate=True
    )
    assert {r["r2_key"] for r in singles_strict} == {
        clean_priv_row["r2_key"],
        gillespie_row["r2_key"],
    }

    _, singles_pure, excluded_pure = select_private_enclave_targets(
        [clean_priv_row, gillespie_row], enforce_license_gate=False
    )
    assert [r["r2_key"] for r in singles_pure] == [gillespie_row["r2_key"]]
    assert any(
        e["r2_key"] == clean_priv_row["r2_key"]
        and e["reason"] == "already_rescued_in_public_silver"
        for e in excluded_pure
    )

    enclave_args = build_enclave_parser().parse_args(
        [
            "--schema-catalog",
            "cat.parquet",
            "--stage-dir",
            str(tmp_path),
            "--allow-license-restricted-zero-pii",
        ]
    )
    assert enclave_args.allow_license_restricted_zero_pii is True
