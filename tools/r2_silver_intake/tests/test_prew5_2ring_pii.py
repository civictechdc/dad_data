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
from r2_silver_intake.cli.normalize_r2_silver import _is_row_admissible, run_geojson_family
from r2_silver_intake.cli.normalize_r2_silver import build_parser as build_silver_parser
from r2_silver_intake.intake.adapters.cvr_canonical import assert_cvr_source_allowed
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    check_catalog_record_pii_gate,
    classify_pii_columns,
    evaluate_ring_routing,
    has_individual_pii,
    is_license_restricted,
    is_path_hard_blocked,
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


def test_allowlist_key_hard_path_blocks_cannot_be_bypassed() -> None:
    """Finding 1 regression: archive member allowlist_key must honor HARD_BLOCK_PATH_PATTERNS."""
    # Benign parent tarball with voter_roll member and clean columns must fail closed.
    member_roll = evaluate_ring_routing(
        ["county", "precinct", "status"],
        r2_key="raw/wy/wy_candidates_bundle.tar.gz",
        allowlist_key="voter_roll_2024.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert member_roll["ring"] == "ring_p_private"
    assert member_roll["admissible_public"] is False
    assert member_roll["has_pii"] is True
    assert member_roll["reason"] == "blocked_path:voter_roll"

    # Exempt parent provisional path must NOT exempt an individual provisional member file.
    member_prov = evaluate_ring_routing(
        ["county", "status"],
        r2_key="raw/ri/provisional/bundle.tar.gz",
        allowlist_key="provisional_voter_2024.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert member_prov["ring"] == "ring_p_private"
    assert member_prov["admissible_public"] is False
    assert member_prov["reason"] == "blocked_path:provisional_"

    # Aggregate provisional CVR mirror export remains exempted when zero PII columns exist.
    mercer_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/mercer/provisional_cvr_export.csv"
    assert is_path_hard_blocked(mercer_key, columns=["county", "votes"]) is None
    mercer_res = evaluate_ring_routing(
        ["county", "votes"],
        r2_key=mercer_key,
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )
    assert mercer_res["ring"] == "ring0_public"
    assert mercer_res["admissible_public"] is True


def test_all_four_gates_fail_closed_on_hard_paths_and_catalog_pii_when_license_gate_off() -> None:
    """Finding 2 regression: hard-blocked paths & catalog PII fail closed with license gate off."""
    for blocked_key in (
        "raw/fetched-tier-bc/tx/voter_roll_2024.csv",
        "raw/fetched-tier-bc/ny/ny_socrata_contributions_2024.csv",
        "raw/fetched-tier-bc/nc/provisional_20241105.csv",
    ):
        # 1. registry.route_probe_record
        rec: dict[str, object] = {
            "r2_key": blocked_key,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "detected_format": "csv",
            "quarantine_reason": "",
            "has_pii_columns": False,
        }
        assert route_probe_record(rec, enforce_license_gate=False) == "quarantine_pii_restricted", (
            blocked_key
        )

        # 2. normalize_r2_silver._is_row_admissible
        ok_s, rsn_s = _is_row_admissible(
            {
                "r2_key": blocked_key,
                "route": "tabular",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "quarantine_reason": "",
            },
            {},
            enforce_license_gate=False,
        )
        assert ok_s is False, blocked_key
        assert rsn_s.startswith("blocked_path:"), rsn_s

        # 3. normalize_r2_archives.is_archive_row_admissible
        ok_a, rsn_a = is_archive_row_admissible(
            {
                "r2_key": f"{blocked_key}.zip",
                "route": "unmapped",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "quarantine_reason": "",
                "stored_bytes": 1024,
            },
            extra_quarantine={},
            max_bytes=10_000,
            enforce_license_gate=False,
        )
        assert ok_a is False, blocked_key
        assert rsn_a.startswith("blocked_path:"), rsn_a

        # 4. cvr_canonical.assert_cvr_source_allowed
        with pytest.raises(ValueError, match="hard-blocked PII path"):
            assert_cvr_source_allowed(
                blocked_key,
                license_class=PRIVATE_RESTRICTED_LICENSE,
                enforce_license_gate=False,
            )

    # Aggregate-provisional CVR export remains allowed by assert_cvr_source_allowed.
    assert_cvr_source_allowed(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/mercer/provisional_cvr_export.csv",
        license_class=PRIVATE_RESTRICTED_LICENSE,
        enforce_license_gate=False,
    )

    # Non-tabular routes with catalog PII columns fail closed across all catalog gates.
    pii_geo_row: dict[str, Any] = {
        "r2_key": "raw/fetched-tier-bc/st_fl_precinct/layer.geojson",
        "route": "geojson",
        "detected_format": "geojson",
        "license_class": PRIVATE_RESTRICTED_LICENSE,
        "quarantine_reason": "",
        "columns_json": json.dumps(["vuid", "name", "precinct"]),
        "pii_columns_json": json.dumps(["vuid"]),
        "has_pii_columns": False,
        "stored_bytes": 1024,
    }
    ok_gate, rsn_gate = check_catalog_record_pii_gate(pii_geo_row, enforce_license_gate=False)
    assert ok_gate is False
    assert "blocked_pii_columns" in rsn_gate
    assert route_probe_record(pii_geo_row, enforce_license_gate=False) == (
        "quarantine_pii_restricted"
    )
    assert _is_row_admissible(pii_geo_row, {}, enforce_license_gate=False)[0] is False
    assert (
        is_archive_row_admissible(
            dict(pii_geo_row, r2_key="raw/fetched-tier-bc/st_fl_precinct/layer.zip"),
            extra_quarantine={},
            max_bytes=10_000,
            enforce_license_gate=False,
        )[0]
        is False
    )


def test_run_geojson_family_blocks_pii_and_strips_drop_cols_when_license_gate_off(
    tmp_path: Path,
) -> None:
    """Finding 2 regression: run_geojson_family checks parsed GeoJSON feature properties."""
    import pandas as pd

    pii_geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-81.5, 28.5]},
                "properties": {"precinct": "01", "vuid": "100200300", "voter_name": "Jane Doe"},
            }
        ],
    }
    clean_audit_geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-81.5, 28.5]},
                "properties": {
                    "precinct": "02",
                    "created_user": "arcgis_svc",
                    "user_ip": "10.0.0.5",
                },
            }
        ],
    }

    pii_key = "raw/fetched-tier-bc/st_fl_precinct/bad_layer.geojson"
    clean_key = "raw/fetched-tier-bc/st_fl_precinct/good_layer.geojson"
    payloads = {
        pii_key: json.dumps(pii_geojson).encode("utf-8"),
        clean_key: json.dumps(clean_audit_geojson).encode("utf-8"),
    }

    class _FakeClient:
        def download_to_file(self, key: str, dest: Path) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payloads[key])

    rows: list[dict[str, Any]] = [
        {
            "r2_key": pii_key,
            "sha256": "a" * 64,
            "source_group": "st_fl_precinct",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "route": "geojson",
            "quarantine_reason": "",
            "stored_bytes": len(payloads[pii_key]),
        },
        {
            "r2_key": clean_key,
            "sha256": "b" * 64,
            "source_group": "st_fl_precinct",
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "route": "geojson",
            "quarantine_reason": "",
            "stored_bytes": len(payloads[clean_key]),
        },
    ]

    rep = run_geojson_family(
        rows,
        client=_FakeClient(),  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=10_000_000,
        upload=False,
        keep_local=True,
        extra_quarantine={},
        enforce_license_gate=False,
    )
    assert rep["processed_files"] == 1
    assert rep["skipped_files"] == 1
    assert "pii_col_gate" in rep["skipped_reasons"]

    out_pq = tmp_path / "silver" / "v1" / "geojson" / "st_fl_precinct.parquet"
    assert out_pq.is_file()
    out_df = pd.read_parquet(out_pq)
    assert list(out_df["source_r2_key"]) == [clean_key]
    props = json.loads(out_df["properties_json"].iloc[0])
    assert props == {"precinct": "02"}
    assert "created_user" not in props
    assert "user_ip" not in props


def test_chunked_2ring_pii_gate_and_cli_flag() -> None:
    from r2_silver_intake.cli.normalize_r2_chunked import (
        build_parser as build_chunked_parser,
    )
    from r2_silver_intake.cli.normalize_r2_chunked import (
        group_and_filter_chunked_archives,
    )

    assert (
        build_chunked_parser()
        .parse_args(["--schema-catalog", "sc.parquet", "--stage-dir", "st"])
        .allow_license_restricted_zero_pii
        is False
    )
    assert (
        build_chunked_parser()
        .parse_args(
            [
                "--schema-catalog",
                "sc.parquet",
                "--stage-dir",
                "st",
                "--allow-license-restricted-zero-pii",
            ]
        )
        .allow_license_restricted_zero_pii
        is True
    )

    rows = [
        {
            "r2_key": "raw/fetched-tier-bc/st_fl_results/2024_results.tar.gz.part000",
            "sha256": "a" * 64,
            "stored_bytes": 1024,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "st_fl_results",
            "has_pii_columns": False,
            "columns_json": json.dumps(["county", "precinct", "votes"]),
        },
        {
            "r2_key": "raw/tx/voter_roll_2024.tar.gz.part000",
            "sha256": "b" * 64,
            "stored_bytes": 1024,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "tx_voters",
            "has_pii_columns": False,
            "columns_json": json.dumps(["county", "status"]),
        },
        {
            "r2_key": "raw/ny/roster_bundle.tar.gz.part000",
            "sha256": "c" * 64,
            "stored_bytes": 1024,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "quarantine_reason": "",
            "route": "quarantine_pii_restricted",
            "source_group": "ny_roster",
            "has_pii_columns": False,
            "columns_json": json.dumps(["vuid", "name", "county"]),
        },
    ]

    # Default enforce_license_gate=True blocks all 3.
    adm_strict, exc_strict = group_and_filter_chunked_archives(rows)
    assert adm_strict == []
    assert len(exc_strict) == 3

    # Pure-PII enforce_license_gate=False admits ONLY the zero-PII archive.
    adm_pure, exc_pure = group_and_filter_chunked_archives(rows, enforce_license_gate=False)
    assert [a.base_key for a in adm_pure] == [
        "raw/fetched-tier-bc/st_fl_results/2024_results.tar.gz"
    ]
    exc_map = {e["base_key"]: e["reason"] for e in exc_pure}
    assert "blocked_path:voter_roll" in exc_map["raw/tx/voter_roll_2024.tar.gz"]
    assert "vuid" in exc_map["raw/ny/roster_bundle.tar.gz"]


def test_chunked_2ring_pii_edge_cases_and_mixed_license_cvr(tmp_path: Path) -> None:
    import pandas as pd

    from r2_silver_intake.cli.normalize_r2_chunked import (
        ChunkedArchive,
        ChunkPart,
        extract_cvr_archive,
        group_and_filter_chunked_archives,
    )

    rows = [
        {
            "r2_key": "raw/ga/flag_pii.tar.gz.part000",
            "sha256": "1" * 64,
            "stored_bytes": 512,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "route": "quarantine_pii_restricted",
            "source_group": "ga_flag",
            "has_pii_columns": True,
            "columns_json": json.dumps(["county", "votes"]),
        },
        {
            "r2_key": "raw/ga/open_quarantined.tar.gz.part000",
            "sha256": "2" * 64,
            "stored_bytes": 512,
            "license_class": "open_academic_civic",
            "route": "quarantine_pii_restricted",
            "source_group": "ga_open",
            "has_pii_columns": False,
            "columns_json": "[]",
        },
        {
            "r2_key": "raw/ga/mislabel.tar.gz.part000",
            "sha256": "3" * 64,
            "stored_bytes": 512,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "route": "quarantine_mislabel",
            "source_group": "ga_mis",
            "has_pii_columns": False,
            "columns_json": json.dumps(["county", "votes"]),
        },
        {
            "r2_key": "raw/ga/pd_na_ok.tar.gz.part000",
            "sha256": "4" * 64,
            "stored_bytes": 512,
            "license_class": PRIVATE_RESTRICTED_LICENSE,
            "route": "quarantine_pii_restricted",
            "source_group": "ga_ok",
            "has_pii_columns": pd.NA,
            "columns_json": json.dumps(["county", "votes"]),
        },
    ]
    adm, exc = group_and_filter_chunked_archives(rows, enforce_license_gate=False)
    assert [a.base_key for a in adm] == ["raw/ga/pd_na_ok.tar.gz"]
    exc_map = {e["base_key"]: e["reason"] for e in exc}
    assert "raw/ga/flag_pii.tar.gz" in exc_map
    assert exc_map["raw/ga/open_quarantined.tar.gz"] == "quarantine_pii_restricted"
    assert exc_map["raw/ga/mislabel.tar.gz"] == "quarantine_mislabel"

    # Mixed-license ChunkedArchive: part001 restricted fails closed when license gate is on.
    mixed_arch = ChunkedArchive(
        base_key="raw/ga/mixed_cvr.zip",
        slug="mixed_cvr",
        category="cvr",
        source_group="ga_cvr",
        source_trust="official_or_primary",
        parts=(
            ChunkPart(
                r2_key="raw/ga/mixed_cvr.zip.part000",
                part_index=0,
                sha256="a" * 64,
                stored_bytes=100,
                license_class="open_academic_civic",
                quarantine_reason="",
                route="cvr_canonical",
                source_group="ga_cvr",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
            ChunkPart(
                r2_key="raw/ga/mixed_cvr.zip.part001",
                part_index=1,
                sha256="b" * 64,
                stored_bytes=100,
                license_class=PRIVATE_RESTRICTED_LICENSE,
                quarantine_reason="",
                route="quarantine_pii_restricted",
                source_group="ga_cvr",
                source_trust="official_or_primary",
                vendor_hint="",
            ),
        ),
        total_bytes=200,
    )
    dummy = tmp_path / "dummy.zip"
    dummy.write_bytes(b"")
    with pytest.raises(ValueError, match="PII-restricted"):
        extract_cvr_archive(
            mixed_arch,
            dummy,
            "a" * 64,
            tmp_root=tmp_path,
            stage_dir=tmp_path,
            client=None,
            bucket="test",
            upload=False,
            keep_local=True,
            extra_quarantine={},
            enforce_license_gate=True,
        )
