"""Offline DI tests for 2-ring Private Silver dry-run promotion auditor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from h1_fixtures import _df_to_parquet_bytes, _MockR2Client, _stage_enclave_object
import pandas as pd
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.private_silver_promotion import (
    DRYRUN_SCHEMA_VERSION,
    ParquetInspection,
    audit_private_silver_catalog,
    inspect_local_parquet,
    main,
    make_r2_parquet_inspector,
)
from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE


def _write_pq(path: Path, df: pd.DataFrame) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return path


def _artifact(
    family: str,
    name: str,
    raw_keys: list[str],
    *,
    rows: int = 100,
    cols: int = 5,
    size: int = 2048,
) -> dict[str, Any]:
    srk = f"silver_private/v1/{family}/{name}"
    return {
        "silver_r2_key": srk,
        "receipt_r2_key": f"{srk}.sha256.json",
        "raw_r2_keys": raw_keys,
        "license_class": "public_domain_state",
        "row_count": rows,
        "col_count": cols,
        "parquet_bytes": size,
        "parquet_sha256": "a" * 64,
        "parquet_md5": "b" * 32,
    }


def test_private_silver_promotion_dryrun_2ring_routing_and_planted_controls(tmp_path: Path) -> None:
    # Build real local Parquets in tmp_path so inspect_local_parquet runs end-to-end offline.
    clean_cvr_df = pd.DataFrame(
        [
            {
                "vendor_format": "ess_cvr_xlsx",
                "source_r2_key": "raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/umatilla.xlsx",
                "source_sha256": "c" * 64,
                "source_trust": "official_or_primary",
                "reconciled_vs_official": False,
                "jurisdiction_name": "Umatilla County, OR",
                "election_label": "2026 General",
                "precinct_name": "Pct 1",
                "ballot_type": "Mail",
                "contest_name": "Governor",
                "selection_name": "Alice",
                "party": "DEM",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 42,
            }
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    clean_gis_df = pd.DataFrame(
        {
            "source_r2_key": [
                "raw/fetched-tier-bc/tier26a_cloud_unicorns/in_vote_centers/p.geojson"
            ],
            "feature_name": ["Courthouse"],
            "coords_valid": [True],
            "lon_min": [-87.06],
            "lat_min": [41.47],
        }
    )
    bad_crs_gis_df = pd.DataFrame(
        {
            "source_r2_key": [
                "raw/fetched-tier-bc/p2/loc_mn_hennepin/BOUNDARIES_MapServer_10.json"
            ],
            "feature_name": ["Ward 1"],
            "coords_valid": [False],
            "lon_min": [478000.0],
            "lat_min": [4980000.0],
        }
    )
    clean_tab_df = pd.DataFrame({"county": ["Utah"], "registered_voters": [12000]})
    nyt_df = pd.DataFrame({"geoid": ["37001"], "votes_dem": [500], "votes_rep": [600]})
    # Planted negative control 1: real voter PII columns hidden behind benign-looking path.
    hidden_pii_df = pd.DataFrame(
        {"county": ["Travis"], "vuid": ["1002345678"], "first_name": ["Jane"], "last_name": ["Doe"]}
    )
    # Planted negative control 2: clean column names, SSN pattern embedded in row value.
    planted_ssn_df = pd.DataFrame(
        {"county": ["Wake"], "notes": ["Record 123-45-6789 flagged"], "count": [15]}
    )
    # Planted negative control 3: PA SURE-ID voter column on provisional challenge list.
    sure_id_df = pd.DataFrame(
        {"name": ["Jane Voter"], "sure_id_name": ["123456789-01"], "code_1": ["C1"]}
    )
    # Planted negative control 4: banner-pushed unnamed:_0.._3 columns must hold for reparse.
    unnamed_df = pd.DataFrame(
        {"unnamed:_0": ["County"], "unnamed:_1": ["Dem"], "unnamed:_2": ["Rep"]}
    )

    pq_map = {
        "silver_private/v1/cvr_canonical/priv_cvr_clark_confidential.parquet": _write_pq(
            tmp_path / "clark.parquet", clean_cvr_df
        ),
        "silver_private/v1/cvr_canonical/priv_cvr_umatilla.parquet": _write_pq(
            tmp_path / "umatilla.parquet", clean_cvr_df
        ),
        "silver_private/v1/geojson/priv_gis_in_porter.parquet": _write_pq(
            tmp_path / "porter.parquet", clean_gis_df
        ),
        "silver_private/v1/geojson/priv_gis_mn_hennepin_bad_crs.parquet": _write_pq(
            tmp_path / "hennepin.parquet", bad_crs_gis_df
        ),
        "silver_private/v1/tabular/priv_tab_ut_nvra.parquet": _write_pq(
            tmp_path / "ut_nvra.parquet", clean_tab_df
        ),
        "silver_private/v1/tabular/priv_tab_nyt_2024_national_nc.parquet": _write_pq(
            tmp_path / "nyt.parquet", nyt_df
        ),
        "silver_private/v1/tabular/priv_tab_hidden_pii.parquet": _write_pq(
            tmp_path / "hidden_pii.parquet", hidden_pii_df
        ),
        "silver_private/v1/tabular/priv_tab_planted_ssn.parquet": _write_pq(
            tmp_path / "planted_ssn.parquet", planted_ssn_df
        ),
        "silver_private/v1/tabular/priv_tab_sure_id.parquet": _write_pq(
            tmp_path / "sure_id.parquet", sure_id_df
        ),
        "silver_private/v1/tabular/priv_tab_unnamed_excel.parquet": _write_pq(
            tmp_path / "unnamed.parquet", unnamed_df
        ),
    }

    def _inspector(art: dict[str, Any], family: str) -> ParquetInspection:
        return inspect_local_parquet(pq_map[art["silver_r2_key"]], family=family)

    private_catalog = {
        "families": {
            "pdf_reports": {
                "artifacts": [
                    _artifact(
                        "pdf_reports",
                        "priv_pdf_summary.parquet",
                        ["raw/fetched-tier-bc/tier27/ct/ct_2014g_169_towns.tar"],
                    )
                ]
            },
            "cvr_canonical": {
                "artifacts": [
                    _artifact(
                        "cvr_canonical",
                        "priv_cvr_clark_confidential.parquet",
                        [
                            "raw/fetched-tier-bc/tier29c_mirrors_cloud_cvr/nv/"
                            "nv_clark_20241105_cvr_export_nov_final_confidential_orig.zip"
                        ],
                    ),
                    _artifact(
                        "cvr_canonical",
                        "priv_cvr_umatilla.parquet",
                        [
                            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/"
                            "umatilla_2026g_Nov3-2026_Cast_Vote_Record.xlsx"
                        ],
                    ),
                ]
            },
            "geojson": {
                "artifacts": [
                    _artifact(
                        "geojson",
                        "priv_gis_in_porter.parquet",
                        [
                            "raw/fetched-tier-bc/tier26a_cloud_unicorns/in_vote_centers/"
                            "porter/in_porter_official_voting_centers_gis.geojson"
                        ],
                    ),
                    _artifact(
                        "geojson",
                        "priv_gis_mn_hennepin_bad_crs.parquet",
                        [
                            "raw/fetched-tier-bc/p2/loc_mn_minneapolis_hennepin_precincts_gis/"
                            "mn_hennepin_precincts/BOUNDARIES_MapServer_10.json"
                        ],
                    ),
                ]
            },
            "tabular": {
                "artifacts": [
                    _artifact(
                        "tabular",
                        "priv_tab_ut_nvra.parquet",
                        ["raw/fetched-tier-bc/mail_ut/ut_nvra_monthly_county/jan24.csv"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_nyt_2024_national_nc.parquet",
                        [
                            "raw/fetched-tier-bc/tier24d_newsroom_thinktank_deltas/"
                            "nyt_2024_national_nc/precincts-with-results.csv.gz"
                        ],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_5f_voter_roll.parquet",
                        ["raw/fetched-tier-bc/p2/5f_voter_roll_aggs/nc_voters.csv"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_ga_absentee.parquet",
                        ["raw/fetched-tier-bc/browser_harvest/ga_absentee/A-12311.zip"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_pl94_superseded.parquet",
                        ["raw/fetched-tier-bc/p2/precinct_block_weights_2020/ca2020_pl.zip"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_hidden_pii.parquet",
                        ["raw/fetched-tier-bc/tier5_county_tx/tx_county_results.csv"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_planted_ssn.parquet",
                        ["raw/fetched-tier-bc/tier1_nc/nc_county_notes.csv"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_sure_id.parquet",
                        ["raw/fetched-tier-bc/tier27/pa/phila_2022p_challenge.xlsx"],
                    ),
                    _artifact(
                        "tabular",
                        "priv_tab_unnamed_excel.parquet",
                        [
                            "raw/fetched-tier-bc/local_browser_harvest/nv_vr_2026/nv_2026_excel_0.xlsx"
                        ],
                    ),
                ]
            },
        }
    }

    report = audit_private_silver_catalog(
        private_catalog,
        parquet_inspector=_inspector,
        max_workers=1,
    )

    assert report["schema_version"] == DRYRUN_SCHEMA_VERSION
    assert report["mode"] == "read_only_dry_run"
    assert report["mutations_performed"] == 0
    assert_no_private_leaks(report, label="test_priv_dryrun")

    # Never echo raw SSN value into dry-run receipt!
    serialized = json.dumps(report)
    assert "123-45-6789" not in serialized

    summary = report["summary"]
    assert summary["total_catalog_tables"] == 14
    assert summary["audited_non_pdf_tables"] == 13
    assert summary["excluded_out_of_scope_pdf_tables"] == 1
    assert summary["promote_candidate_count"] == 3
    assert summary["hold_explicit_review_count"] == 4
    assert summary["ring1_permanent_block_count"] == 5
    assert summary["excluded_superseded_or_control_count"] == 1

    promoted_keys = {r["silver_r2_key"] for r in report["promote_candidates"]}
    assert promoted_keys == {
        "silver_private/v1/cvr_canonical/priv_cvr_umatilla.parquet",
        "silver_private/v1/geojson/priv_gis_in_porter.parquet",
        "silver_private/v1/tabular/priv_tab_ut_nvra.parquet",
    }

    held_by_key = {r["silver_r2_key"]: r["reason"] for r in report["held_for_review"]}
    assert held_by_key == {
        "silver_private/v1/cvr_canonical/priv_cvr_clark_confidential.parquet": (
            "hold_confidential_filename_review"
        ),
        "silver_private/v1/tabular/priv_tab_nyt_2024_national_nc.parquet": (
            "hold_restricted_license_review"
        ),
        "silver_private/v1/geojson/priv_gis_mn_hennepin_bad_crs.parquet": (
            "hold_geojson_invalid_coords_reparse"
        ),
        "silver_private/v1/tabular/priv_tab_unnamed_excel.parquet": (
            "hold_headerless_synthetic_columns"
        ),
    }

    blocked_by_key = {r["silver_r2_key"]: r for r in report["ring1_permanent_blocks"]}
    assert set(blocked_by_key) == {
        "silver_private/v1/tabular/priv_tab_5f_voter_roll.parquet",
        "silver_private/v1/tabular/priv_tab_ga_absentee.parquet",
        "silver_private/v1/tabular/priv_tab_hidden_pii.parquet",
        "silver_private/v1/tabular/priv_tab_planted_ssn.parquet",
        "silver_private/v1/tabular/priv_tab_sure_id.parquet",
    }
    assert (
        "sure_id_name"
        in blocked_by_key["silver_private/v1/tabular/priv_tab_sure_id.parquet"]["pii_columns"]
    )
    assert (
        "vuid"
        in blocked_by_key["silver_private/v1/tabular/priv_tab_hidden_pii.parquet"]["pii_columns"]
    )
    assert blocked_by_key["silver_private/v1/tabular/priv_tab_planted_ssn.parquet"][
        "ssn_columns"
    ] == ["notes"]


def test_private_silver_p2_holds_missing_coords_valid_empty_raw_keys_and_sanitizes_tmp_err(
    tmp_path: Path,
) -> None:
    # (a) GeoJSON missing coords_valid column fails closed to hold_explicit_review.
    no_coords_gis = _write_pq(
        tmp_path / "no_coords.parquet",
        pd.DataFrame({"feature_name": ["Site A"], "lon_min": [-87.0], "lat_min": [41.0]}),
    )
    # (b) Clean tabular Parquet with empty raw_r2_keys=[] fails closed to hold_explicit_review.
    no_raw_tab = _write_pq(
        tmp_path / "no_raw.parquet",
        pd.DataFrame({"county": ["Ada"], "votes": [100]}),
    )
    pq_map = {
        "silver_private/v1/geojson/priv_gis_no_coords_valid.parquet": no_coords_gis,
        "silver_private/v1/tabular/priv_tab_no_raw_keys.parquet": no_raw_tab,
    }
    catalog = {
        "families": {
            "geojson": {
                "artifacts": [
                    _artifact(
                        "geojson",
                        "priv_gis_no_coords_valid.parquet",
                        ["raw/fetched-tier-bc/tier26a_cloud_unicorns/in_vote_centers/a.geojson"],
                    )
                ]
            },
            "tabular": {
                "artifacts": [
                    _artifact("tabular", "priv_tab_no_raw_keys.parquet", []),
                ]
            },
        }
    }
    report = audit_private_silver_catalog(
        catalog,
        parquet_inspector=lambda art, fam: inspect_local_parquet(
            pq_map[art["silver_r2_key"]], family=fam
        ),
        max_workers=1,
    )
    assert report["summary"]["promote_candidate_count"] == 0
    held = {r["silver_r2_key"]: r["reason"] for r in report["held_for_review"]}
    assert held == {
        "silver_private/v1/geojson/priv_gis_no_coords_valid.parquet": (
            "hold_geojson_missing_coords_valid"
        ),
        "silver_private/v1/tabular/priv_tab_no_raw_keys.parquet": "hold_missing_raw_provenance",
    }

    # (c) make_r2_parquet_inspector sanitizes temp dir paths in OSError messages.
    class _FailingClient:
        def download_to_file(self, key: str, dest: Path, **_: Any) -> None:
            raise OSError(f"Permission denied writing {dest}")

    inspector = make_r2_parquet_inspector(_FailingClient())  # type: ignore[arg-type]
    res = inspector(
        {
            "silver_r2_key": "silver_private/v1/tabular/broken.parquet",
            "row_count": 5,
        },
        "tabular",
    )
    assert res.inspection_error
    assert "<tmp>" in res.inspection_error or "path redacted" in res.inspection_error
    assert_no_private_leaks({"err": res.inspection_error}, label="sanitized_inspection_error")


def _dry_run_inputs(client: _MockR2Client):
    """A real-shaped unlicensed artifact and labeled aggregates with a second source."""
    clean = "raw/stats/clean.csv"
    sources = {
        "restricted": "raw/stats/restricted.csv",
        "held": "raw/stats/held.csv",
        "missing": "raw/stats/missing.csv",
    }
    records = [
        {"r2_key": clean, "license_class": "public_domain_state"},
        {"r2_key": sources["restricted"], "license_class": PRIVATE_RESTRICTED_LICENSE},
        {
            "r2_key": sources["held"],
            "license_class": "public_domain_county",
            "disposition": "quarantine_unreviewed",
        },
    ]
    entries = []
    for label in ("clean", *sources):
        art = _stage_enclave_object(
            client,
            family="tabular",
            filename=f"{label}.parquet",
            df=pd.DataFrame({"county": ["Test"], "votes": [120]}),
            raw_r2_keys=[clean] if label == "clean" else [clean, sources[label]],
        )
        if label != "clean":
            art["license_class"] = "public_domain_state"
        entries.append(art)
    return {"families": {"tabular": {"artifacts": entries}}}, records


def _assert_catalog_decisions(report: dict[str, Any]):
    assert [Path(r["silver_r2_key"]).stem for r in report["promote_candidates"]] == ["clean"]
    held = {Path(r["silver_r2_key"]).stem: r["reason"] for r in report["held_for_review"]}
    assert held == {"held": "quarantine_unreviewed", "missing": "unreviewed_license"}
    (blocked,) = report["ring1_permanent_blocks"]
    assert Path(blocked["silver_r2_key"]).stem == "restricted"
    assert blocked["license_restricted"]
    assert blocked["reason"] == f"blocked_license:{PRIVATE_RESTRICTED_LICENSE}"


@pytest.mark.parametrize("workers", [1, 3])
def test_dry_run_consults_every_raw_license(workers: int):
    client = _MockR2Client()
    catalog, rows = _dry_run_inputs(client)
    report = audit_private_silver_catalog(
        catalog,
        schema_lookup={r["r2_key"]: r for r in rows},
        parquet_inspector=make_r2_parquet_inspector(client),
        max_workers=workers,
    )
    _assert_catalog_decisions(report)


def test_dry_run_cli_reads_schema_and_fails_if_missing(tmp_path: Path):
    client = _MockR2Client()
    catalog, rows = _dry_run_inputs(client)
    client.put_raw("manifests/silver_private_catalog.v1.json", json.dumps(catalog).encode())
    output = tmp_path / "report.json"
    args = ["--out-json", str(output)]
    with pytest.raises(FileNotFoundError, match="schema_catalog"):
        main(args, client=client)
    assert not output.exists()
    client.put_raw("manifests/schema_catalog.parquet", _df_to_parquet_bytes(pd.DataFrame(rows)))
    assert main(args, client=client) == 0
    _assert_catalog_decisions(json.loads(output.read_text(encoding="utf-8")))
    assert not client.uploaded and not client.deleted
