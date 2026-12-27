"""Unit tests for Wave 5 Stream W5-Router (registry, PII policy, oracle remaps, overrides, CLI)."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from r2_silver_intake.cli.probe_r2_archive import main as probe_cli_main
from r2_silver_intake.cli.probe_r2_archive import recompute_catalog_routes
from r2_silver_intake.intake.oracle import (
    KNOWN_MANUAL_REVIEW_GATES,
    KNOWN_MISLABELED_MIRROR_KEYS,
    MirrorFileInput,
    RemapDirective,
    check_geo_state_consistency,
    evaluate_mirror_batch,
    lookup_mirror_quarantine_or_remap,
)
from r2_silver_intake.intake.overrides import (
    IntakeOverride,
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.pii_policy import (
    HARD_BLOCK_PATH_PATTERNS,
    check_catalog_record_pii_gate,
    classify_pii_columns,
    sanitize_dataframe_for_silver,
)
from r2_silver_intake.intake.registry import (
    SCHEMA_CATALOG_COLUMNS,
    detect_pii_columns,
    route_probe_record,
)
from r2_silver_intake.intake.schema_probe import (
    probe_bytes_sample,
    sniff_magic_format,
)
from r2_silver_intake.intake.writers import write_schema_catalog

_US_STATES = frozenset(
    {"AR", "CA", "DC", "FL", "IL", "IN", "MI", "MN", "MO", "PA", "TX", "WI", "WY"}
)

_S1_REMAP_KEYS: dict[str, tuple[str, str, str | None, str]] = {
    "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz": (
        "MO",
        "Greene",
        None,
        "cvr_canonical",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz": (
        "MO",
        "Gasconade",
        "2024P",
        "cvr_canonical",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz": (
        "PA",
        "Erie",
        "2020G",
        "cvr_canonical",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__lycoming__cvr.csv.gz": (
        "PA",
        "Lycoming",
        "2020G",
        "cvr_canonical",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz"
    ): (
        "IL",
        "McLean",
        "2022P",
        "cvr_canonical",
    ),
    "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip": (
        "TX",
        "Taylor",
        "2020G",
        "cvr_canonical",
    ),
    (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/mi/"
        "Oakland-CVRExport-7-5-2022_09-27-25_AM.zip"
    ): (
        "CA",
        "Statewide",
        "2021",
        "cvr_canonical",
    ),
    "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz": (
        "MN",
        "Statewide",
        None,
        "geojson",
    ),
    (
        "raw/fetched-tier-bc/tier14_greedy_wave5/aud_MO/"
        "57de30_MST-2026-Post-Election-Audit-Report.pdf"
    ): (
        "FL",
        "Clay",
        "2026",
        "pdf_report",
    ),
    "raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf": (
        "IN",
        "Carroll",
        "2020",
        "pdf_report",
    ),
    "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv": (
        "AR",
        "Faulkner",
        "2020",
        "tabular",
    ),
}


def _make_gpkg_bytes() -> bytes:
    """Minimal 100-byte SQLite3 + GPKG application_id header at offset 68."""
    header = bytearray(100)
    header[0:16] = b"SQLite format 3\x00"
    header[68:72] = b"GPKG"
    return bytes(header)


# ---------------------------------------------------------------------------
# 1. Registry Routing & Magic Sniffing
# ---------------------------------------------------------------------------


def test_registry_odcs_gpkg_fvap_json_split_and_clearballot_sidecars() -> None:
    # Priority 10: .odcs.json and .odcs.json.gz -> skip_control_plane
    for odcs_key in ("raw/contracts/table.odcs.json", "raw/contracts/table.odcs.json.gz"):
        assert (
            route_probe_record({"r2_key": odcs_key, "detected_format": "json"})
            == "skip_control_plane"
        )

    # Priority 60 exclusions: ClearBallot sidecars & Faulkner manifest fall through to tabular
    for sidecar in (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.precincts.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.contests.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.choices.csv",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.parties.csv.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sheboygan.precincts_1_.csv.gz",
        "raw/fetched-tier-bc/tier4_serp_ar/cvr_mirror/ar_faulkner_2020_manifest.csv",
    ):
        assert route_probe_record({"r2_key": sidecar, "detected_format": "csv"}) == "tabular", (
            sidecar
        )

    # Priority 60 admissions: Clinton CVR CSV & standalone non-quarantined Dominion JSON CVR
    assert (
        route_probe_record(
            {
                "r2_key": (
                    "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__clinton__cvr.csv.gz"
                ),
                "detected_format": "csv",
            }
        )
        == "cvr_canonical"
    )
    assert (
        route_probe_record(
            {
                "r2_key": "raw/fetched-tier-bc/co/el_paso/CvrExport_0.json.gz",
                "detected_format": "json",
            }
        )
        == "cvr_canonical"
    )
    # Quarantined Dominion JSON duplicates (Alcona/Gogebic/Otero) MUST stay quarantined at P30!
    for dup_key in (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__alcona__CvrExport_0.json.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__gogebic__CvrExport_3.json.gz",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz",
    ):
        assert (
            route_probe_record(
                {
                    "r2_key": dup_key,
                    "detected_format": "json",
                    "vendor_hint": "dominion_json_cvr",
                    "quarantine_reason": "DUPLICATE_UNRESOLVED_DOMINION_JSON",
                }
            )
            == "quarantine_mislabel"
        )

    # Priority 30 remap bypass: remap_active or override_remap bypasses P30, still enforces P40 PII
    assert (
        route_probe_record(
            {
                "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
                "detected_format": "csv",
                "quarantine_reason": "MISLABELED_CYCLE",
                "remap_active": True,
            }
        )
        == "cvr_canonical"
    )
    assert (
        route_probe_record(
            {
                "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
                "detected_format": "csv",
                "quarantine_reason": "override_remap:PA:Erie:2020G",
            }
        )
        == "cvr_canonical"
    )
    # Remap MUST NOT bypass Priority 40 PII quarantine!
    assert (
        route_probe_record(
            {
                "r2_key": "raw/tx/voter_roll_2024.csv",
                "detected_format": "csv",
                "remap_active": True,
                "remap_route": "tabular",
            }
        )
        == "quarantine_pii_restricted"
    )

    # Priority 80: GeoPackage (.gpkg / .gpkg.gz) -> geojson (never corrupt binary/gzip!)
    assert (
        route_probe_record({"r2_key": "raw/wi/WI_precincts.gpkg.gz", "detected_format": "gpkg"})
        == "geojson"
    )
    assert (
        route_probe_record({"r2_key": "raw/ak/aleutians.gpkg", "detected_format": "sqlite"})
        == "geojson"
    )
    assert (
        route_probe_record({"r2_key": "raw/ak/aleutians.gpkg", "detected_format": ""}) == "geojson"
    )

    # Priority 90 (json_enr) vs Priority 95 (json_tabular)
    for enr_rec in (
        {"r2_key": "raw/a.json", "detected_format": "json", "vendor_hint": "enhancedvoting_json"},
        {"r2_key": "raw/b.json", "detected_format": "json", "vendor_hint": "az_cdn_json"},
        {"r2_key": "raw/c.json", "detected_format": "json", "vendor_hint": "tally_enr_json"},
        {
            "r2_key": "raw/d.json",
            "detected_format": "json",
            "vendor_hint": "vt_electionresults_json",
        },
        {"r2_key": "raw/ar_tally_enr/results.json.gz", "detected_format": "json"},
        {"r2_key": "raw/mo_tally_enr/FullDataFile.json", "detected_format": "json"},
        {"r2_key": "raw/vt_electionresults/2024.json", "detected_format": "json"},
    ):
        assert route_probe_record(enr_rec) == "json_enr", enr_rec

    assert (
        route_probe_record(
            {"r2_key": "raw/census/acs_summary.json", "detected_format": "json", "vendor_hint": ""}
        )
        == "json_tabular"
    )

    # Priority 120: fvap_evag XML -> tabular
    assert (
        route_probe_record({"r2_key": "raw/fvap_evag/2024_states.xml", "detected_format": "xml"})
        == "tabular"
    )
    assert (
        route_probe_record(
            {
                "r2_key": "raw/other/doc.xml",
                "detected_format": "xml",
                "vendor_hint": "fvap_evag_xml",
            }
        )
        == "tabular"
    )
    assert (
        route_probe_record(
            {"r2_key": "raw/other/unknown.xml", "detected_format": "xml", "vendor_hint": ""}
        )
        == "unmapped"
    )


def test_schema_probe_magic_sniffing_and_vendor_hints() -> None:
    # .odcs.json / .odcs.json.gz -> control + skip_control_plane
    odcs_raw = b'{"apiVersion":"v3.0.0","kind":"DataContract"}'
    assert sniff_magic_format(odcs_raw, "raw/foo/bar.odcs.json") == "control"
    assert sniff_magic_format(gzip.compress(odcs_raw), "raw/foo/bar.odcs.json.gz") == "control"
    pr_odcs = probe_bytes_sample(odcs_raw, r2_key="raw/foo/bar.odcs.json", sha256="1" * 64)
    assert pr_odcs.detected_format == "control"
    assert pr_odcs.route == "skip_control_plane"

    # GeoPackage raw + gzipped -> gpkg + geopackage + geojson
    gpkg_raw = _make_gpkg_bytes()
    assert sniff_magic_format(gpkg_raw, "raw/wi/precincts.gpkg") == "gpkg"
    assert sniff_magic_format(gpkg_raw, "raw/wi/unknown.bin") == "gpkg"
    assert sniff_magic_format(gzip.compress(gpkg_raw), "raw/wi/precincts.gpkg.gz") == "gpkg"
    # Plain SQLite without GPKG marker stays sqlite
    plain_sqlite = b"SQLite format 3\x00" + b"\x00" * 84
    assert sniff_magic_format(plain_sqlite, "raw/db/index.sqlite") == "sqlite"

    pr_gpkg = probe_bytes_sample(
        gzip.compress(gpkg_raw),
        r2_key="raw/tier21d/WI_precincts.gpkg.gz",
        sha256="2" * 64,
    )
    assert pr_gpkg.detected_format == "gpkg"
    assert pr_gpkg.vendor_hint == "geopackage"
    assert pr_gpkg.route == "geojson"

    # fvap_evag XML -> fvap_evag_xml + tabular
    fvap_xml = b'<?xml version="1.0"?><EvagStates><State name="VA"/></EvagStates>'
    pr_fvap = probe_bytes_sample(
        fvap_xml,
        r2_key="raw/tier1/fvap_evag/evag_2024.xml",
        sha256="3" * 64,
    )
    assert pr_fvap.detected_format == "xml"
    assert pr_fvap.vendor_hint == "fvap_evag_xml"
    assert pr_fvap.route == "tabular"

    # Tally ENR & VT ElectionResults vs generic JSON
    generic_json = b'{"records":[{"state":"MO","count":42}]}'
    pr_ar = probe_bytes_sample(
        generic_json, r2_key="raw/tier18/ar_tally_enr/file.json", sha256="4" * 64
    )
    assert pr_ar.vendor_hint == "tally_enr_json"
    assert pr_ar.route == "json_enr"

    pr_vt = probe_bytes_sample(
        generic_json, r2_key="raw/tier18/vt_electionresults/2024.json", sha256="5" * 64
    )
    assert pr_vt.vendor_hint == "vt_electionresults_json"
    assert pr_vt.route == "json_enr"

    pr_tab = probe_bytes_sample(generic_json, r2_key="raw/census/acs_summary.json", sha256="6" * 64)
    assert pr_tab.route == "json_tabular"


# ---------------------------------------------------------------------------
# 2. PII Policy False Positives & Strict Negative Controls
# ---------------------------------------------------------------------------


def test_pii_policy_false_positive_rescues_and_probe_routing() -> None:
    # 1. Ballot measure "STEM CELL" in Tehama CVR
    tehama_col = (
        "14 AUTHORIZES BONDS TO CONTINUE FUNDING STEM CELL AND OTHER MEDICAL RESEARCH. "
        "INITIATIVE STATUTE. (Vote For=1)"
    )
    assert detect_pii_columns([tehama_col]) == []
    pol_tehama = classify_pii_columns(
        [tehama_col, "Precinct"],
        r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__tehama__cvr.csv.gz",
    )
    assert pol_tehama["admissible"] is True

    # 2. Census PDB phone response rates & CDC SVI mobile home metrics
    pdb_csv = (
        b"GIDTR,State,County,phone_response_rate_cen_2020,phone_return_rate_cen_2020\n"
        b"01001020100,01,001,1.2,1.1\n"
    )
    pr_pdb = probe_bytes_sample(pdb_csv, r2_key="raw/census/pdb2026tr.csv", sha256="a" * 64)
    assert pr_pdb.route == "tabular"
    pol_pdb = classify_pii_columns(
        ["GIDTR", "phone_response_rate_cen_2020", "phone_return_rate_cen_2020"],
        r2_key="raw/census/pdb2026tr.csv",
    )
    assert pol_pdb["admissible"] is True
    sanitize_dataframe_for_silver(
        pd.DataFrame(
            {
                "GIDTR": ["01"],
                "phone_response_rate_cen_2020": [1.2],
                "phone_return_rate_cen_2020": [1.1],
            }
        ),
        pol_pdb,
    )

    svi_cols = ["FIPS", "E_MOBILE", "M_MOBILE", "EP_MOBILE", "MP_MOBILE", "EPL_MOBILE", "F_MOBILE"]
    pol_svi = classify_pii_columns(svi_cols, r2_key="raw/cdc/SVI_2022_US_county.csv")
    assert pol_svi["admissible"] is True
    sanitize_dataframe_for_silver(pd.DataFrame({c: [1] for c in svi_cols}), pol_svi)

    # 3. Law/statute datasets (jloffredo_laws, vrl_bill_database, policy/sdi, sdi_2.0)
    law_cols = [
        "state",
        "year",
        "voterid_any_new",
        "voterid_photo",
        "general_voterid",
        "primary_voterid",
    ]
    for law_key in (
        "raw/policy/jloffredo_laws/laws.csv",
        "raw/policy/vrl_bill_database.csv",
        "raw/policy/sdi/sdi_2.0_panel.csv",
    ):
        pol_law = classify_pii_columns(law_cols, r2_key=law_key)
        assert pol_law["admissible"] is True, law_key
        sanitize_dataframe_for_silver(pd.DataFrame({c: ["1"] for c in law_cols}), pol_law)
        # Real voter IDs / SSN / DOB / res_addr MUST remain blocked on law datasets!
        for bad_col in ("voter_reg_num", "ssn", "dob", "res_addr"):
            assert classify_pii_columns([*law_cols, bad_col], r2_key=law_key)["admissible"] is False

    # 4. Candidate datasets (governance/lde, ledb_candidatelevel, ma_pd43)
    cand_cols = [
        "office",
        "full_name",
        "firstname",
        "lastname",
        "first_name",
        "middle_name",
        "last_name",
    ]
    for cand_key in (
        "raw/governance/lde/ledb_candidatelevel.csv",
        "raw/ma/ma_pd43_2024_results.csv",
    ):
        pol_cand = classify_pii_columns(cand_cols, r2_key=cand_key)
        assert pol_cand["admissible"] is True, cand_key
        sanitize_dataframe_for_silver(pd.DataFrame({c: ["X"] for c in cand_cols}), pol_cand)

    # 5. Public office / checkbook / CKAN / API schemas / municipal_wards / clerk-office
    office_cases = [
        ("raw/d2_finance/election_vendor_checkbooks/tx.csv", ["vendor", "oem_phone", "contact"]),
        ("raw/verified_voting_2026/equip.csv", ["county", "poll_phone", "field_phone"]),
        ("raw/tx_ckan_catalog/packages.json", ["title", "author_email", "maintainer_email"]),
        (
            "raw/courtlistener/api_schemas/search.json",
            ["endpoint", "recap_email", "scrapers_scotus_email"],
        ),
        ("raw/eac_jsonapi/eac_voting_system_test_lab.json", ["lab", "municipal_elections_email"]),
        ("raw/tier3_wi/wi_municipal_wards_july_2026.geojson.gz", ["GEOID", "CONTACT"]),
        (
            "raw/vt_sos_vcgi/vt_clerk-office_locations.geojson",
            ["Town", "FirstName", "LastName", "Email"],
        ),
    ]
    for rk, cols in office_cases:
        pol = classify_pii_columns(cols, r2_key=rk)
        assert pol["admissible"] is True, (rk, pol)
        sanitize_dataframe_for_silver(pd.DataFrame({c: ["x"] for c in cols}), pol)

    # Clerk directory MUST fail closed if any voter_id / dob / ssn / res_addr appears!
    for bad in ("voter_id", "dob", "ssn", "res_addr"):
        pol_bad = classify_pii_columns(
            ["Town", "FirstName", "LastName", "Email", bad],
            r2_key="raw/vt_sos_vcgi/vt_clerk-office_locations.geojson",
        )
        assert pol_bad["admissible"] is False, bad

    # 6. check_catalog_record_pii_gate: eval_cols is authoritative over stale has_pii_columns
    ok_rescued, _ = check_catalog_record_pii_gate(
        {
            "r2_key": "raw/census/pdb2026tr.csv",
            "columns_json": json.dumps(["GIDTR", "phone_response_rate_cen_2020"]),
            "pii_columns_json": json.dumps(["phone_response_rate_cen_2020"]),
            "has_pii_columns": True,
        }
    )
    assert ok_rescued is True
    # Empty eval_cols with has_pii_columns=True MUST still block!
    ok_empty, rsn_empty = check_catalog_record_pii_gate(
        {"r2_key": "raw/fl/unknown.csv", "has_pii_columns": True}
    )
    assert ok_empty is False and rsn_empty == "has_pii_columns"


def test_pii_policy_negative_controls_strictly_blocked() -> None:
    # Hard-blocked paths MUST remain strictly blocked even with clean columns!
    for pat in (
        "provisional_",
        "nc_provisional",
        "registration_repair",
        "ny_socrata_contributions",
        "ny_socrata_disclosures",
        "ny_socrata_filers",
        "voter_file",
        "voter_roll",
    ):
        assert pat in HARD_BLOCK_PATH_PATTERNS
        pol = classify_pii_columns(
            ["county", "total_count"],
            r2_key=f"raw/state/{pat}_2024.csv",
        )
        assert pol["admissible"] is False, pat

    # Personal phone/cell/mobile/name tricks MUST remain blocked!
    for bad_col in (
        "cell_phone",
        "voter_cell",
        "stem_cell_ssn",
        "e_mobile_owner_first_name",
        "voter_phone_response",
        "phone",
        "mobile",
    ):
        pol = classify_pii_columns(["county", bad_col], r2_key="raw/generic/data.csv")
        assert pol["admissible"] is False, bad_col


# ---------------------------------------------------------------------------
# 3. Overrides Schema + Oracle S1 Remaps & S2 Dedup + Geo Consistency
# ---------------------------------------------------------------------------


def test_overrides_schema_validation_and_s1_superseded_entries(tmp_path: Path) -> None:
    overrides = load_intake_overrides()
    for rk, (st, cty, cyc, route) in _S1_REMAP_KEYS.items():
        ov = match_intake_override(rk, overrides)
        assert ov is not None, rk
        assert ov.remap_state == st
        assert ov.remap_county == cty
        assert ov.remap_cycle == cyc
        assert ov.remap_route == route

    # Superseded Socrata & Vivid JSON skips
    for sup_key in (
        "raw/fetched-tier-bc/local_browser_harvest/or_socrata/or_8h6y_5uec.csv",
        "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/vivid_2026_ballot_and_turnout.json",
        "raw/fetched-tier-bc/local_browser_harvest/nv_vivid/turnout-seed.json",
    ):
        ov = match_intake_override(sup_key, overrides)
        assert ov is not None and ov.format == "superseded_skip", sup_key

    # Reject blank remap fields
    bad_path = tmp_path / "bad_overrides.json"
    bad_path.write_text(
        json.dumps([{"match_r2_key": "raw/x.csv", "remap_state": "   ", "reason": "bad"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="remap_state"):
        load_intake_overrides(bad_path)


def test_oracle_s1_remaps_vs_duplicates_manual_gates_and_geo_consistency() -> None:
    # 1. All 11 S1 remap keys resolve to (None, RemapDirective)
    for rk, (st, cty, cyc, route) in _S1_REMAP_KEYS.items():
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        assert q_entry is None, rk
        assert isinstance(remap_dir, RemapDirective)
        assert remap_dir.remap_state == st
        assert remap_dir.remap_county == cty
        assert remap_dir.remap_cycle == cyc
        assert remap_dir.remap_route == route

    # 2. All non-remapped KNOWN_MISLABELED_MIRROR_KEYS (46 keys incl. 37+ duplicates & dc/xyz_csv)
    # MUST still resolve to fail-closed quarantine!
    non_remapped = [k for k in KNOWN_MISLABELED_MIRROR_KEYS if k not in _S1_REMAP_KEYS]
    assert len(non_remapped) >= 37
    assert "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz" in non_remapped
    for rk in non_remapped:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(rk)
        assert q_entry is not None, rk
        assert remap_dir is None, rk

    # 3. Manual gates (Hubbardton & Pelham) CANNOT be bypassed even by custom overrides!
    fake_override = IntakeOverride(
        match_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip",
        remap_state="VT",
        remap_route="cvr_canonical",
        reason="attempt bypass",
    )
    for gate_key in KNOWN_MANUAL_REVIEW_GATES:
        q_entry, remap_dir = lookup_mirror_quarantine_or_remap(gate_key, overrides=(fake_override,))
        assert q_entry == KNOWN_MANUAL_REVIEW_GATES[gate_key]
        assert remap_dir is None

    # 4. evaluate_mirror_batch with apply_remap_overrides=True admits S1, blocks duplicates & PII
    batch_records = [
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
            state_folder="PA",
            expected_year="2026",
            header_text="Erie General Election 2020,5.5.12.1",
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf",
            state_folder="IN",
            expected_year="2022",
            header_text=(
                "SUMMARY REPT CARROLL COUNTY OFFICIAL RESULTS 2020 "
                "REGISTERED VOTERS 10 BALLOTS CAST 5"
            ),
            pdf_pages=4,
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz",
            state_folder="DC",
            expected_year="2024",
            header_text="2024 Gasconade Primary",
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz",
            state_folder="DC",
            expected_year="2024",
            header_text="2024 Gasconade Primary",
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip",
            state_folder="WI",
            expected_year="2020",
            zip_members=("Exit checklist.pdf",),
        ),
    ]
    verdicts = {
        v.r2_key: v for v in evaluate_mirror_batch(batch_records, apply_remap_overrides=True)
    }
    assert (
        verdicts["raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"].verdict
        == "REMAPPED_ADMIT_L1"
    )
    assert (
        verdicts[
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"
        ].admissible_for_l1
        is True
    )
    assert (
        verdicts["raw/fetched-tier-bc/tier4_serp_in/cvr/in_carroll_2022_cvr.pdf"].verdict
        == "REMAPPED_ADMIT_L1"
    )
    assert (
        verdicts["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"].admissible_for_l1
        is True
    )
    assert (
        verdicts["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"].admissible_for_l1
        is False
    )
    # S1 remap with PII zip member MUST STILL fail closed!
    assert (
        verdicts[
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
        ].admissible_for_l1
        is False
    )

    # 5. check_geo_state_consistency honors overrides.json & explicit remapped_state
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz",
            "MN",
            valid_states=_US_STATES,
        )
        is None
    )
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/tier4_serp_wy/wy_rds_precinct_school_districts.geojson.gz",
            "WY",
            valid_states=_US_STATES,
        )
        is not None
    )
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip",
            "TX",
            valid_states=_US_STATES,
        )
        is None
    )
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz",
            "MO",
            valid_states=_US_STATES,
        )
        is None
    )
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/other_file.csv",
            "TX",
            valid_states=_US_STATES,
            remapped_state="TX",
        )
        is None
    )
    assert (
        check_geo_state_consistency(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/other_file.csv",
            "TX",
            valid_states=_US_STATES,
        )
        is not None
    )


# ---------------------------------------------------------------------------
# 4. CLI probe_r2_archive.py --existing-catalog --recompute-routes
# ---------------------------------------------------------------------------


def _catalog_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "r2_key": "raw/x.csv",
        "sha256": "0" * 64,
        "source_group": "g",
        "source_slug": "s",
        "license_class": "open_academic_civic",
        "stored_bytes": 100,
        "raw_bytes": 100,
        "declared_ext": ".csv",
        "detected_format": "csv",
        "encoding": "utf-8",
        "delimiter": ",",
        "has_bom": False,
        "header_row_index": 0,
        "header_row_span": 1,
        "col_count": 2,
        "header_sig": "abcd1234abcd1234",
        "columns_json": "[]",
        "vendor_hint": "",
        "quarantine_reason": "",
        "pii_columns_json": "[]",
        "route": "unmapped",
        "source_trust": "official_or_primary",
        "sample_preview": "",
    }
    base.update(overrides)
    return base


def test_probe_cli_existing_catalog_incremental_and_recompute_routes(tmp_path: Path) -> None:
    existing_rows = [
        _catalog_row(
            r2_key="raw/contracts/schema.odcs.json",
            declared_ext=".json",
            detected_format="json",
            route="json_enr",
        ),
        _catalog_row(
            r2_key="raw/tier21d/WI_precincts.gpkg.gz",
            declared_ext=".gpkg.gz",
            detected_format="sqlite",
            route="unmapped",
        ),
        _catalog_row(
            r2_key="raw/tier1/fvap_evag/2024.xml",
            declared_ext=".xml",
            detected_format="xml",
            route="unmapped",
        ),
        _catalog_row(
            r2_key="raw/census/generic_api.json",
            declared_ext=".json",
            detected_format="json",
            route="json_enr",
        ),
        _catalog_row(
            r2_key="raw/tier18/ar_tally_enr/results.json.gz",
            declared_ext=".json.gz",
            detected_format="json",
            route="json_enr",
        ),
        _catalog_row(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz",
            declared_ext=".csv.gz",
            detected_format="csv",
            quarantine_reason="MISLABELED_CYCLE",
            route="quarantine_mislabel",
        ),
        _catalog_row(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz",
            declared_ext=".csv.gz",
            detected_format="skipped",
            quarantine_reason="MISLABELED_STATE",
            route="quarantine_mislabel",
        ),
        _catalog_row(
            r2_key="raw/census/pdb2026tr.csv",
            detected_format="csv",
            columns_json=json.dumps(["GIDTR", "phone_response_rate_cen_2020"]),
            pii_columns_json=json.dumps(["phone_response_rate_cen_2020"]),
            route="quarantine_pii_restricted",
        ),
        _catalog_row(
            r2_key="raw/fl/voter_roster_bad.csv",
            detected_format="csv",
            columns_json=json.dumps(["voter_id", "first_name", "last_name"]),
            pii_columns_json=json.dumps(["voter_id", "first_name", "last_name"]),
            route="quarantine_pii_restricted",
        ),
    ]
    existing_pq = tmp_path / "existing_catalog.parquet"
    write_schema_catalog(
        pd.DataFrame(existing_rows, columns=list(SCHEMA_CATALOG_COLUMNS)),
        existing_pq,
    )

    # 1. Empty new-entries run with --recompute-routes MUST succeed with zero network / token!
    manifest_same = tmp_path / "manifest_same.json"
    manifest_same.write_text(
        json.dumps(
            [{"r2_key": r["r2_key"], "sha256": r["sha256"], "bytes": 100} for r in existing_rows]
        ),
        encoding="utf-8",
    )
    out_recomp = tmp_path / "recomputed.parquet"
    unmapped_recomp = tmp_path / "unmapped.json"
    rc = probe_cli_main(
        [
            "--manifest",
            str(manifest_same),
            "--existing-catalog",
            str(existing_pq),
            "--recompute-routes",
            "--out",
            str(out_recomp),
            "--unmapped-json",
            str(unmapped_recomp),
        ]
    )
    assert rc == 0
    df_rec = pd.read_parquet(out_recomp)
    assert list(df_rec["r2_key"]) == sorted(df_rec["r2_key"])
    routes = dict(zip(df_rec["r2_key"], df_rec["route"]))
    assert routes["raw/contracts/schema.odcs.json"] == "skip_control_plane"
    assert routes["raw/tier21d/WI_precincts.gpkg.gz"] == "geojson"
    assert routes["raw/tier1/fvap_evag/2024.xml"] == "tabular"
    assert routes["raw/census/generic_api.json"] == "json_tabular"
    assert routes["raw/tier18/ar_tally_enr/results.json.gz"] == "json_enr"
    assert (
        routes["raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"]
        == "cvr_canonical"
    )
    assert (
        routes["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"]
        == "quarantine_mislabel"
    )
    assert routes["raw/census/pdb2026tr.csv"] == "tabular"
    assert routes["raw/fl/voter_roster_bad.csv"] == "quarantine_pii_restricted"
    assert json.loads(unmapped_recomp.read_text(encoding="utf-8"))["total_probed"] == len(
        existing_rows
    )

    # 2. Incremental run with 1 new entry: skips all existing keys, fetches ONLY the new key!
    fetched_keys: list[str] = []

    def _fake_fetch(_client: object, key: str, max_bytes: int = 0, **_kwargs: object) -> bytes:
        _ = max_bytes
        fetched_keys.append(key)
        return b"County,Precinct,Votes\nAda,P01,42\n"

    manifest_plus = tmp_path / "manifest_plus.json"
    manifest_plus.write_text(
        json.dumps(
            [
                *[
                    {"r2_key": r["r2_key"], "sha256": r["sha256"], "bytes": 100}
                    for r in existing_rows
                ],
                {"r2_key": "raw/new_tier/id_ada_2024.csv", "sha256": "9" * 64, "bytes": 40},
            ]
        ),
        encoding="utf-8",
    )
    out_merged = tmp_path / "merged.parquet"
    with (
        patch("r2_silver_intake.cli.probe_r2_archive.load_r2_token", return_value="fake-token"),
        patch(
            "r2_silver_intake.cli.probe_r2_archive._fetch_r2_prefix_stream",
            side_effect=_fake_fetch,
        ),
    ):
        rc2 = probe_cli_main(
            [
                "--manifest",
                str(manifest_plus),
                "--existing-catalog",
                str(existing_pq),
                "--recompute-routes",
                "--out",
                str(out_merged),
            ]
        )
    assert rc2 == 0
    assert fetched_keys == ["raw/new_tier/id_ada_2024.csv"]
    df_merged = pd.read_parquet(out_merged)
    assert len(df_merged) == len(existing_rows) + 1
    assert list(df_merged["r2_key"]) == sorted(df_merged["r2_key"])
    assert (
        dict(zip(df_merged["r2_key"], df_merged["route"]))["raw/new_tier/id_ada_2024.csv"]
        == "tabular"
    )

    # Sanity check direct recompute_catalog_routes helper preserves Alcona quarantine
    alcona = recompute_catalog_routes(
        [
            _catalog_row(
                r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__alcona__CvrExport_0.json.gz",
                detected_format="json",
                vendor_hint="dominion_json_cvr",
                route="cvr_canonical",
            )
        ]
    )
    assert alcona[0]["quarantine_reason"] == "DUPLICATE_UNRESOLVED_DOMINION_JSON"
    assert alcona[0]["route"] == "quarantine_mislabel"


# ---------------------------------------------------------------------------
# 5. Blind Review Regression Tests (Findings 1-5)
# ---------------------------------------------------------------------------


def test_review_finding1_remap_route_suppressed_on_ocr_and_probe_error(tmp_path: Path) -> None:
    from r2_silver_intake.intake.schema_probe import probe_manifest_entries

    aud_pdf = (
        "raw/fetched-tier-bc/tier14_greedy_wave5/aud_MO/"
        "57de30_MST-2026-Post-Election-Audit-Report.pdf"
    )
    erie_cvr = "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"

    # 1a. route_probe_record directly
    assert (
        route_probe_record(
            {
                "r2_key": aud_pdf,
                "detected_format": "pdf",
                "quarantine_reason": "OCR_REQUIRED",
                "remap_active": True,
                "remap_route": "pdf_report",
            }
        )
        == "pdf_needs_ocr"
    )
    assert (
        route_probe_record(
            {
                "r2_key": aud_pdf,
                "detected_format": "pdf",
                "vendor_hint": "pdf_scanned_needs_ocr",
                "quarantine_reason": "",
                "remap_active": True,
                "remap_route": "pdf_report",
            }
        )
        == "pdf_needs_ocr"
    )
    assert (
        route_probe_record(
            {
                "r2_key": erie_cvr,
                "detected_format": "probe_error",
                "quarantine_reason": "PROBE_ERROR:TimeoutError:timed out",
                "remap_active": True,
                "remap_route": "cvr_canonical",
            }
        )
        == "unmapped"
    )

    # 1b. probe_bytes_sample with OCR_REQUIRED in extra_quarantine_keys
    pr_ocr = probe_bytes_sample(
        b"%PDF-1.7\n1 0 obj\n",
        r2_key=aud_pdf,
        sha256="a" * 64,
        extra_quarantine_keys={aud_pdf: "OCR_REQUIRED"},
    )
    assert pr_ocr.quarantine_reason == "OCR_REQUIRED"
    assert pr_ocr.route == "pdf_needs_ocr"

    # 1c. probe_manifest_entries pre_route with OCR_REQUIRED skips fetch and routes to pdf_needs_ocr
    fetches: list[str] = []
    df_pre, _ = probe_manifest_entries(
        [{"r2_key": aud_pdf, "sha256": "b" * 64, "bytes": 1000}],
        fetch_sample_fn=lambda k, _n: fetches.append(k) or b"%PDF-1.7\n",
        out_parquet=tmp_path / "pre_ocr.parquet",
        min_free_gib=1.0,
        extra_quarantine_keys={aud_pdf: "OCR_REQUIRED"},
    )
    assert fetches == []
    assert list(df_pre["route"]) == ["pdf_needs_ocr"]

    # 1d. recompute_catalog_routes suppresses remap_route on OCR_REQUIRED, scanned PDF, probe_error
    recomp = recompute_catalog_routes(
        [
            _catalog_row(
                r2_key=aud_pdf,
                declared_ext=".pdf",
                detected_format="pdf",
                quarantine_reason="OCR_REQUIRED",
                route="pdf_report",
            ),
            _catalog_row(
                r2_key=aud_pdf,
                declared_ext=".pdf",
                detected_format="pdf",
                vendor_hint="pdf_scanned_needs_ocr",
                quarantine_reason="",
                route="pdf_report",
            ),
            _catalog_row(
                r2_key=erie_cvr,
                declared_ext=".csv.gz",
                detected_format="probe_error",
                quarantine_reason="PROBE_ERROR:RuntimeError:500",
                route="cvr_canonical",
            ),
        ]
    )
    assert recomp[0]["route"] == "pdf_needs_ocr"
    assert recomp[1]["route"] == "pdf_needs_ocr"
    assert recomp[2]["route"] == "unmapped"


def test_review_finding2_agg_metric_and_ballot_candidate_negative_controls() -> None:
    for bad_col in (
        "f_mobile_phone",
        "m_mobile_number",
        "e_mobile_email",
        "num_mobile_tel",
        "f_mobile_contact",
        "my_phone_return_email",
        "candidate_first_name_phone",
        "office_email_first_name",
    ):
        pol = classify_pii_columns(["county", bad_col], r2_key="raw/generic/stats.csv")
        assert pol["admissible"] is False, f"expected blocked for {bad_col}: {pol}"

    assert detect_pii_columns(["candidate_first_name_phone"]) == ["candidate_first_name_phone"]
    assert detect_pii_columns(["office_email_first_name"]) == ["office_email_first_name"]


def test_review_finding3_remap_ignores_quarantined_sibling_sha_dup() -> None:
    shared_sha = "deadbeef" * 8
    records = [
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz",
            state_folder="DC",
            expected_year="2024",
            sha256=shared_sha,
            header_text="2024 Gasconade Primary",
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz",
            state_folder="DC",
            expected_year="2024",
            sha256=shared_sha,
            header_text="2024 Gasconade Primary",
        ),
    ]
    verdicts = {v.r2_key: v for v in evaluate_mirror_batch(records, apply_remap_overrides=True)}
    v_primary = verdicts["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"]
    v_dup = verdicts["raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"]
    assert v_primary.verdict == "REMAPPED_ADMIT_L1"
    assert v_primary.admissible_for_l1 is True
    assert v_dup.admissible_for_l1 is False

    # Two non-quarantined cross-state keys sharing a SHA-256 MUST still fail closed!
    cross_records = [
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz",
            state_folder="DC",
            expected_year="2024",
            sha256=shared_sha,
            header_text="2024 Gasconade Primary",
        ),
        MirrorFileInput(
            r2_key="raw/fetched-tier-bc/unseen_mirror/tx/tx_unseen_2024_cvr.csv.gz",
            state_folder="TX",
            expected_year="2024",
            sha256=shared_sha,
            header_text="2024 Gasconade Primary",
        ),
    ]
    cross_verdicts = {
        v.r2_key: v for v in evaluate_mirror_batch(cross_records, apply_remap_overrides=True)
    }
    assert (
        cross_verdicts[
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
        ].admissible_for_l1
        is False
    )


def test_review_finding4_gpkg_magic_and_route_guards() -> None:
    # Empty or non-SQLite binary .gpkg MUST NOT sniff as gpkg
    assert sniff_magic_format(b"", "raw/wi/empty.gpkg") == "binary"
    assert sniff_magic_format(b"\x00\x01\x02\x03" * 32, "raw/wi/corrupt.gpkg") == "binary"
    assert sniff_magic_format(b"<html><body>WAF</body></html>", "raw/wi/waf.gpkg") == "html"
    assert sniff_magic_format(b"\x1f\x8b\x08\x00truncated", "raw/wi/broken.gpkg.gz") == "gzip"

    # Corrupt/truncated/non-GIS detected_format with .gpkg(.gz) MUST NOT route to geojson
    for bad_fmt in ("binary", "gzip", "html", "probe_error", "control"):
        assert (
            route_probe_record({"r2_key": "raw/wi/layer.gpkg", "detected_format": bad_fmt})
            == "unmapped"
        ), bad_fmt
        assert (
            route_probe_record({"r2_key": "raw/wi/layer.gpkg.gz", "detected_format": bad_fmt})
            == "unmapped"
        ), bad_fmt


def test_review_finding5_recompute_reprobes_skipped_s1_remap_rows(tmp_path: Path) -> None:
    erie_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"
    dup_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"
    probed_key = "raw/census/pdb2026tr.csv"

    existing_rows = [
        _catalog_row(
            r2_key=erie_key,
            sha256="1" * 64,
            declared_ext=".csv.gz",
            detected_format="skipped",
            quarantine_reason="MISLABELED_CYCLE",
            columns_json="[]",
            header_sig="",
            vendor_hint="",
            route="quarantine_mislabel",
        ),
        _catalog_row(
            r2_key=dup_key,
            sha256="2" * 64,
            declared_ext=".csv.gz",
            detected_format="skipped",
            quarantine_reason="MISLABELED_STATE",
            route="quarantine_mislabel",
        ),
        _catalog_row(
            r2_key=probed_key,
            sha256="3" * 64,
            detected_format="csv",
            columns_json=json.dumps(["GIDTR", "phone_response_rate_cen_2020"]),
            pii_columns_json=json.dumps(["phone_response_rate_cen_2020"]),
            route="quarantine_pii_restricted",
        ),
    ]
    existing_pq = tmp_path / "existing.parquet"
    write_schema_catalog(
        pd.DataFrame(existing_rows, columns=list(SCHEMA_CATALOG_COLUMNS)),
        existing_pq,
    )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            [{"r2_key": r["r2_key"], "sha256": r["sha256"], "bytes": 200} for r in existing_rows]
        ),
        encoding="utf-8",
    )

    fetched: list[str] = []
    erie_sample = gzip.compress(
        (
            "Erie General Election 2020,5.5.12.1,,,,\n"
            ",President (Vote For=1),President (Vote For=1),US Rep (Vote For=1),\n"
            ",Alice,Bob,Carol,\n"
            ",DEM,REP,DEM,\n"
            "Cast Vote Record,Tabulator,Batch,Precinct,Ballot Type\n"
            "1,10,1,P1,Mail\n"
        ).encode("utf-8")
    )

    def _fake_fetch(_client: object, key: str, max_bytes: int = 0, **_kwargs: object) -> bytes:
        _ = max_bytes
        fetched.append(key)
        assert key == erie_key
        return erie_sample

    out_pq = tmp_path / "out.parquet"
    with (
        patch("r2_silver_intake.cli.probe_r2_archive.load_r2_token", return_value="fake-token"),
        patch(
            "r2_silver_intake.cli.probe_r2_archive._fetch_r2_prefix_stream",
            side_effect=_fake_fetch,
        ),
    ):
        rc = probe_cli_main(
            [
                "--manifest",
                str(manifest),
                "--existing-catalog",
                str(existing_pq),
                "--recompute-routes",
                "--out",
                str(out_pq),
            ]
        )

    assert rc == 0
    # ONLY the formerly-skipped S1 remap row is re-probed (probed_key & dup_key skipped!)
    assert fetched == [erie_key]
    df_out = pd.read_parquet(out_pq).set_index("r2_key")
    assert df_out.loc[erie_key, "route"] == "cvr_canonical"
    assert df_out.loc[erie_key, "detected_format"] == "csv"
    assert df_out.loc[erie_key, "vendor_hint"] == "dominion_csv_4row"
    assert df_out.loc[erie_key, "header_sig"] != ""
    assert json.loads(df_out.loc[erie_key, "columns_json"]) != []
    assert df_out.loc[dup_key, "route"] == "quarantine_mislabel"
    assert df_out.loc[probed_key, "route"] == "tabular"


# ---------------------------------------------------------------------------
# 6. Fix-Forward Router, PII Policy, Checkpoint & Audit Regression Tests
# ---------------------------------------------------------------------------


def test_ff_middle_dot_part_archives_and_parties_sidecar() -> None:
    # Middle-dot multi-part archives route to skip_ballot_image_parts at Priority 50.
    for part_key in (
        "raw/tier21/tigerweb_sldl_2026_national.part01.geojson.gz",
        "raw/tier21/tx_bexar_2026_official_results_and_audits.part00.tar.gz",
        "raw/tier4/ballot_images.zip.part000",
        "raw/tier4/ballot_images.zip.parts.json",
    ):
        assert (
            route_probe_record({"r2_key": part_key, "detected_format": "geojson"})
            == "skip_ballot_image_parts"
        ), part_key

    # ClearBallot *.parties.csv.gz MUST NOT match skip_ballot_image_parts!
    assert (
        route_probe_record(
            {
                "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Wasco.parties.csv.gz",
                "detected_format": "csv",
            }
        )
        == "tabular"
    )


def test_ff_residual_mobile_num_and_candidate_suffix_fail_closed() -> None:
    # e_mobile_num / f_mobile_num / m_mobile_num MUST fail closed!
    for bad_mobile in ("e_mobile_num", "f_mobile_num", "m_mobile_num", "ep_mobile_num"):
        pol = classify_pii_columns(["FIPS", bad_mobile], r2_key="raw/cdc/SVI_2022_US_county.csv")
        assert pol["admissible"] is False, f"expected blocked for {bad_mobile}: {pol}"

    # mobile_home_num / mobile_homes_num MUST still be admitted as benign!
    for ok_mh in ("mobile_home_num", "mobile_homes_num", "num_mobile_homes"):
        pol_ok = classify_pii_columns(["FIPS", ok_mh], r2_key="raw/census/housing.csv")
        assert pol_ok["admissible"] is True, f"expected benign for {ok_mh}: {pol_ok}"
        sanitize_dataframe_for_silver(pd.DataFrame({"FIPS": ["01001"], ok_mh: [12]}), pol_ok)

    # candidate_first_name_{addr,street,signature,mail,res,home} MUST fail closed in BOTH
    # detect_pii_columns (registry.py) and classify_pii_columns (pii_policy.py)!
    for bad_cand in (
        "candidate_first_name_addr",
        "candidate_first_name_address",
        "candidate_first_name_street",
        "candidate_first_name_signature",
        "candidate_first_name_mail",
        "candidate_first_name_mailing",
        "candidate_first_name_res",
        "candidate_first_name_home",
    ):
        assert detect_pii_columns([bad_cand]) == [bad_cand], bad_cand
        pol_c = classify_pii_columns(["office", bad_cand], r2_key="raw/generic/ballot.csv")
        assert pol_c["admissible"] is False, f"expected blocked for {bad_cand}: {pol_c}"

    # Legitimate candidate name columns remain allowed.
    assert detect_pii_columns(["Candidate First Name", "Full Name On Ballot"]) == []
    pol_good = classify_pii_columns(
        ["Candidate First Name", "Full Name On Ballot"], r2_key="raw/generic/ballot.csv"
    )
    assert pol_good["admissible"] is True


def test_ff_schema_catalog_v2_three_false_positive_unlocks_and_negative_controls() -> None:
    # 1. driver_license_compact on Correlates of State Policy (cspp / correlates_state_policy)
    cspp_key = "raw/acad/acad_cspp_correlates_state_policy/cspp_june_2021.csv"
    pol_cspp = classify_pii_columns(["state", "year", "driver_license_compact"], r2_key=cspp_key)
    assert pol_cspp["admissible"] is True, pol_cspp
    clean_cspp, _ = sanitize_dataframe_for_silver(
        pd.DataFrame({"state": ["VA"], "year": [2020], "driver_license_compact": [1]}), pol_cspp
    )
    assert len(clean_cspp) == 1
    # Negative controls: blocked on non-policy dataset, blocked with real PII, dl_num stays blocked
    assert (
        classify_pii_columns(["state", "driver_license_compact"], r2_key="raw/generic/people.csv")[
            "admissible"
        ]
        is False
    )
    assert (
        classify_pii_columns(["state", "driver_license_compact", "ssn"], r2_key=cspp_key)[
            "admissible"
        ]
        is False
    )
    assert (
        classify_pii_columns(["state", "driver_license_num"], r2_key=cspp_key)["admissible"]
        is False
    )

    # 2. voter_reg (exact) on aggregate precinct election results (dzkgsj / hidden_election_colls)
    dz_key = "raw/fetched-tier-bc/acad_dataverse_hidden_election_colls/dzkgsj/full_2024.tab"
    dz_cols = ["GEOID", "county", "PREC_ID1", "G16votes", "voter_reg"]
    pol_dz = classify_pii_columns(dz_cols, r2_key=dz_key)
    assert pol_dz["admissible"] is True, pol_dz
    clean_dz, rename_dz = sanitize_dataframe_for_silver(
        pd.DataFrame({c: ["1"] for c in dz_cols}), pol_dz
    )
    assert rename_dz.get("voter_reg") == "registered_voters_total"
    assert "registered_voters_total" in clean_dz.columns
    # Negative controls: voter_reg_num / voter_reg_id / missing vote totals / generic dataset / PII
    for bad_col in ("voter_reg_num", "voter_reg_id", "voter_reg_date", "ssn", "first_name"):
        assert classify_pii_columns([*dz_cols, bad_col], r2_key=dz_key)["admissible"] is False, (
            bad_col
        )
    assert classify_pii_columns(["county", "voter_reg"], r2_key=dz_key)["admissible"] is False
    assert (
        classify_pii_columns(dz_cols, r2_key="raw/generic/voter_table.csv")["admissible"] is False
    )

    # 3. cdc_wonder_provisional_county aggregate mortality table
    cdc_key = (
        "raw/fetched-tier-bc/local_browser_harvest/cdc_wonder/"
        "cdc_wonder_provisional_county_2024.csv"
    )
    pol_cdc = classify_pii_columns(["County Code", "Year", "Deaths"], r2_key=cdc_key)
    assert pol_cdc["admissible"] is True, pol_cdc
    assert (
        route_probe_record(
            {
                "r2_key": cdc_key,
                "detected_format": "csv",
                "columns_json": json.dumps(["County Code", "Year", "Deaths"]),
            }
        )
        == "tabular"
    )
    # Negative controls: voter provisional files & cdc_wonder with PII stay strictly blocked!
    for blocked_prov in (
        "raw/fetched-tier-bc/tier1_nc/nc_provisional/provisional_20241105.txt",
        "raw/nv/washoe_2026_general_provisional_report.csv",
        "raw/ne/ne_provisional_data.json",
        "raw/fl/provisional_ballots_2024.txt",
    ):
        assert (
            classify_pii_columns(["county", "count"], r2_key=blocked_prov)["admissible"] is False
        ), blocked_prov
    assert classify_pii_columns(["County", "first_name"], r2_key=cdc_key)["admissible"] is False
    assert (
        classify_pii_columns(
            ["County", "Deaths"],
            r2_key="raw/local_browser_harvest/cdc_wonder/cdc_wonder_provisional_voter_roll.csv",
        )["admissible"]
        is False
    )


def test_ff_checkpoint_excludes_skipped_s1_remap_entries(tmp_path: Path) -> None:
    from r2_silver_intake.intake.schema_probe import probe_manifest_entries

    erie_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/pa/2026__erie__cvr.csv.gz"
    sha = "a" * 64
    ckpt = tmp_path / "prior_checkpoint.jsonl"
    # Seed prior checkpoint with a stale detected_format="skipped" row for erie_key.
    ckpt.write_text(
        json.dumps(
            _catalog_row(
                r2_key=erie_key,
                sha256=sha,
                declared_ext=".csv.gz",
                detected_format="skipped",
                quarantine_reason="MISLABELED_CYCLE",
                route="quarantine_mislabel",
            )
        )
        + "\n",
        encoding="utf-8",
    )

    fetched: list[str] = []
    sample_gz = gzip.compress(
        (
            "Erie General Election 2020,5.5.12.1,,,,\n"
            ",President (Vote For=1),President (Vote For=1),,\n"
            ",Alice,Bob,,\n"
            ",DEM,REP,,\n"
            "Cast Vote Record,Tabulator,Batch,Precinct,Ballot Type\n"
            "1,10,1,P1,Mail\n"
        ).encode("utf-8")
    )

    def _fetch(key: str, _nbytes: int) -> bytes:
        fetched.append(key)
        return sample_gz

    df, _ = probe_manifest_entries(
        [{"r2_key": erie_key, "sha256": sha, "bytes": len(sample_gz)}],
        fetch_sample_fn=_fetch,
        out_parquet=tmp_path / "catalog.parquet",
        checkpoint_jsonl=ckpt,
        min_free_gib=0.1,
    )
    assert fetched == [erie_key]
    assert df.loc[0, "detected_format"] == "csv"
    assert df.loc[0, "route"] == "cvr_canonical"
    assert df.loc[0, "vendor_hint"] == "dominion_csv_4row"


def test_ff_audit_gate2_provenance_legiscan_and_s1_remap_guards(tmp_path: Path) -> None:
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory

    # 1. Missing receipt when require_documented_provenance=True -> P0 receipt_file!
    no_rcp_root = tmp_path / "no_rcp"
    (no_rcp_root / "tabular").mkdir(parents=True)
    pd.DataFrame({"county": ["Wake"], "votes": [10]}).to_parquet(
        no_rcp_root / "tabular" / "t.parquet", index=False
    )
    rep_no_rcp = audit_silver_directory(
        no_rcp_root, require_receipts=False, require_documented_provenance=True
    )
    assert rep_no_rcp["verdict"] == "FAIL"
    assert any(
        f["gate"] == "receipt_missing_documented_provenance"
        and f.get("missing") == ["receipt_file"]
        for f in rep_no_rcp["p0_failures"]
    ), rep_no_rcp["p0_failures"]

    # 2. Empty/placeholder lineage, source_urls & non-64-hex promoted_from_enclave_sha256 -> P0!
    bad_lineage_cases = [
        {"source_urls": [""], "raw_sha256": {"raw/a.csv": "a" * 64}},
        {"source_urls": ["https://example.gov/a.csv"], "raw_sha256": {"": ""}},
        {"source_urls": ["https://example.gov/a.csv"], "raw_sha256": {"raw/a.csv": None}},
        {"source_urls": ["https://example.gov/a.csv"], "raw_input_sha256": {"": ""}},
        {"source_urls": ["https://example.gov/a.csv"], "raw_input_sha256": {"raw/a.csv": "  "}},
        {"source_urls": ["https://example.gov/a.csv"], "derived_from": [""]},
        {
            "source_urls": ["https://example.gov/a.csv"],
            "promoted_from_enclave_sha256": "TODO",
        },
    ]
    for idx, rec_payload in enumerate(bad_lineage_cases):
        case_root = tmp_path / f"bad_lin_{idx}"
        (case_root / "tabular").mkdir(parents=True)
        pq_p = case_root / "tabular" / "x.parquet"
        pd.DataFrame({"county": ["Wake"], "votes": [10]}).to_parquet(pq_p, index=False)
        Path(f"{pq_p}.sha256.json").write_text(json.dumps(rec_payload), encoding="utf-8")
        rep = audit_silver_directory(case_root, require_receipts=True)
        assert any(
            f["gate"] == "receipt_missing_documented_provenance" for f in rep["p0_failures"]
        ), (idx, rec_payload, rep["p0_failures"])

    # 3. Hardened is_legiscan: spoofed in-Parquet _source_group="legiscan" with non-LegiScan
    # receipt MUST fail P0 tabular_oversized_json_blob_row!
    big_json = json.dumps({"bill": 1, "payload": ["x" * 200 for _ in range(80)]})
    spoof_root = tmp_path / "spoof_legiscan"
    (spoof_root / "tabular").mkdir(parents=True)
    spoof_pq = spoof_root / "tabular" / "spoofed_1row.parquet"
    pd.DataFrame({"blob": [big_json], "_source_group": ["legiscan"]}).to_parquet(
        spoof_pq, index=False
    )
    Path(f"{spoof_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": ["r2://dad-spicygov-raw/raw/other/spoof.json"],
                "raw_sha256": {"raw/other/spoof.json": "a" * 64},
                "extra_meta": {"source_group": "other_source"},
            }
        ),
        encoding="utf-8",
    )
    rep_spoof = audit_silver_directory(spoof_root, require_receipts=True)
    assert any(f["gate"] == "tabular_oversized_json_blob_row" for f in rep_spoof["p0_failures"]), (
        rep_spoof["p0_failures"]
    )

    # Verified LegiScan receipt (raw/fetched-tier-bc/legiscan/...) PASSES!
    leg_root = tmp_path / "verified_legiscan"
    (leg_root / "tabular").mkdir(parents=True)
    leg_pq = leg_root / "tabular" / "bills_1row.parquet"
    pd.DataFrame({"blob": [big_json]}).to_parquet(leg_pq, index=False)
    Path(f"{leg_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": ["r2://dad-spicygov-raw/raw/fetched-tier-bc/legiscan/2024.json"],
                "raw_sha256": {"raw/fetched-tier-bc/legiscan/2024.json": "a" * 64},
                "extra_meta": {"source_group": "legiscan"},
            }
        ),
        encoding="utf-8",
    )
    rep_leg = audit_silver_directory(leg_root, require_receipts=True)
    assert rep_leg["verdict"] == "PASS", rep_leg["p0_failures"]

    # 4. S1 Remap audit pass (with verified remap receipt) vs unreceipted negative control fail!
    dc_xyz = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
    s1_ok_root = tmp_path / "s1_ok"
    (s1_ok_root / "tabular").mkdir(parents=True)
    s1_pq = s1_ok_root / "tabular" / "mo_gasconade.parquet"
    pd.DataFrame({"county": ["Gasconade"], "votes": [5], "source_r2_key": [dc_xyz]}).to_parquet(
        s1_pq, index=False
    )
    Path(f"{s1_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": [f"r2://dad-spicygov-raw/{dc_xyz}"],
                "raw_sha256": {dc_xyz: "a" * 64},
                "extra_meta": {
                    "remapped_from_r2_key": dc_xyz,
                    "remap_reason": "S1 unique-signal remap to MO Gasconade 2024P",
                },
            }
        ),
        encoding="utf-8",
    )
    rep_s1_ok = audit_silver_directory(s1_ok_root, require_receipts=True)
    assert rep_s1_ok["verdict"] == "PASS", rep_s1_ok["p0_failures"]

    # Unreceipted negative control for dc/xyz.csv.gz MUST fail mislabel_or_manual_quarantine_leak!
    s1_unrec_root = tmp_path / "s1_unreceipted"
    (s1_unrec_root / "tabular").mkdir(parents=True)
    pd.DataFrame({"county": ["Gasconade"], "votes": [5], "source_r2_key": [dc_xyz]}).to_parquet(
        s1_unrec_root / "tabular" / "planted_bad.parquet", index=False
    )
    rep_s1_unrec = audit_silver_directory(s1_unrec_root, require_receipts=False)
    assert any(
        f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep_s1_unrec["p0_failures"]
    ), rep_s1_unrec["p0_failures"]

    # Unremapped duplicate (dc/xyz_csv.csv.gz) even WITH fake remap receipt MUST STILL FAIL!
    dc_dup = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz_csv.csv.gz"
    dup_root = tmp_path / "s1_dup_bad"
    (dup_root / "tabular").mkdir(parents=True)
    dup_pq = dup_root / "tabular" / "dup_bad.parquet"
    pd.DataFrame({"county": ["Gasconade"], "votes": [5], "source_r2_key": [dc_dup]}).to_parquet(
        dup_pq, index=False
    )
    Path(f"{dup_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": [f"r2://dad-spicygov-raw/{dc_dup}"],
                "raw_sha256": {dc_dup: "a" * 64},
                "extra_meta": {"remapped_from_r2_key": dc_dup, "remap_reason": "forged"},
            }
        ),
        encoding="utf-8",
    )
    rep_dup = audit_silver_directory(dup_root, require_receipts=True)
    assert any(f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep_dup["p0_failures"]), (
        rep_dup["p0_failures"]
    )

    # 5. Rule 6 CVR geo_state_consistency: Sauk->TX passes with remap receipt, fails unreceipted!
    from r2_silver_intake.intake.adapters.cvr_canonical import CVR_CANONICAL_COLUMNS

    sauk_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip"
    cvr_row = {
        "vendor_format": "ess_csv",
        "source_r2_key": sauk_key,
        "source_sha256": "b" * 64,
        "source_trust": "unverified_third_party_mirror",
        "reconciled_vs_official": False,
        "jurisdiction_name": "TX",
        "election_label": "2020G",
        "precinct_name": "P1",
        "ballot_type": "Mail",
        "contest_name": "President",
        "selection_name": "Alice",
        "party": "DEM",
        "is_overvote": False,
        "is_undervote": False,
        "is_writein": False,
        "votes": 50,
    }
    cvr_ok_root = tmp_path / "cvr_s1_ok"
    (cvr_ok_root / "cvr_canonical").mkdir(parents=True)
    cvr_ok_pq = cvr_ok_root / "cvr_canonical" / "sauk_tx.parquet"
    pd.DataFrame([cvr_row], columns=list(CVR_CANONICAL_COLUMNS)).to_parquet(cvr_ok_pq, index=False)
    Path(f"{cvr_ok_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "cvr_canonical",
                "parser_version": "1.0",
                "source_urls": [f"r2://dad-spicygov-raw/{sauk_key}"],
                "raw_sha256": {sauk_key: "b" * 64},
                "extra_meta": {
                    "remapped_from_r2_key": sauk_key,
                    "remap_reason": "S1 remap WI Sauk -> TX Taylor",
                },
            }
        ),
        encoding="utf-8",
    )
    rep_cvr_ok = audit_silver_directory(cvr_ok_root, require_receipts=True)
    assert rep_cvr_ok["verdict"] == "PASS", rep_cvr_ok["p0_failures"]

    cvr_bad_root = tmp_path / "cvr_s1_unrec"
    (cvr_bad_root / "cvr_canonical").mkdir(parents=True)
    pd.DataFrame([cvr_row], columns=list(CVR_CANONICAL_COLUMNS)).to_parquet(
        cvr_bad_root / "cvr_canonical" / "sauk_unrec.parquet", index=False
    )
    rep_cvr_bad = audit_silver_directory(cvr_bad_root, require_receipts=False)
    bad_gates = {f["gate"] for f in rep_cvr_bad["p0_failures"]}
    assert {"mislabel_or_manual_quarantine_leak", "cvr_cross_state_misattribution"}.issubset(
        bad_gates
    ), rep_cvr_bad["p0_failures"]

    # 6. LA VSAP without verified CandidateCodes codebook receipt MUST still fail P0!
    la_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz"
    la_bad_root = tmp_path / "la_unverified"
    (la_bad_root / "tabular").mkdir(parents=True)
    la_bad_pq = la_bad_root / "tabular" / "la_bad.parquet"
    pd.DataFrame({"county": ["LA"], "votes": [5], "source_r2_key": [la_key]}).to_parquet(
        la_bad_pq, index=False
    )
    Path(f"{la_bad_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": [f"r2://dad-spicygov-raw/{la_key}"],
                "raw_sha256": {la_key: "c" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_la_bad = audit_silver_directory(la_bad_root, require_receipts=True)
    assert any(
        f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep_la_bad["p0_failures"]
    ), rep_la_bad["p0_failures"]

    # 7. Arbitrary underscore data files (tabular/_helper.parquet) MUST NOT bypass Gate 2!
    helper_root = tmp_path / "underscore_helper"
    (helper_root / "tabular").mkdir(parents=True)
    helper_pq = helper_root / "tabular" / "_helper.parquet"
    pd.DataFrame({"county": ["Wake"], "votes": [10]}).to_parquet(helper_pq, index=False)
    # 7a. Missing receipt -> P0 receipt_missing_documented_provenance!
    rep_helper_no_rcp = audit_silver_directory(
        helper_root, require_receipts=False, require_documented_provenance=True
    )
    assert any(
        f["gate"] == "receipt_missing_documented_provenance"
        and f.get("file") == "tabular/_helper.parquet"
        and f.get("missing") == ["receipt_file"]
        for f in rep_helper_no_rcp["p0_failures"]
    ), rep_helper_no_rcp["p0_failures"]
    # 7b. Receipt with empty source_urls & empty raw_sha256 -> P0!
    Path(f"{helper_pq}.sha256.json").write_text(
        json.dumps({"source_urls": [], "raw_sha256": {"": ""}}), encoding="utf-8"
    )
    rep_helper_bad = audit_silver_directory(helper_root, require_receipts=True)
    assert any(
        f["gate"] == "receipt_missing_documented_provenance"
        and f.get("file") == "tabular/_helper.parquet"
        and {"source_urls", "raw_lineage"}.issubset(set(f.get("missing") or ()))
        for f in rep_helper_bad["p0_failures"]
    ), rep_helper_bad["p0_failures"]


def test_ff_timeseries_marker_scoped_to_eac_eavs_only() -> None:
    # Unrelated datasets containing bare "timeseries/" MUST NOT get EAVS/NVRA PII allowance!
    pol_residents = classify_pii_columns(
        ["state", "email", "phone"],
        r2_key="raw/state/timeseries/county_residents.csv",
    )
    assert pol_residents["admissible"] is False, pol_residents

    # Even when path has "clerk" (office directory), EAVS-only columns like b1_email_tot and
    # provisional_ballots_no_dl_number MUST NOT be unlocked by bare "timeseries/"!
    pol_clerks_eavs = classify_pii_columns(
        ["state", "b1_email_tot", "provisional_ballots_no_dl_number"],
        r2_key="raw/state/timeseries/county_clerks.csv",
    )
    assert pol_clerks_eavs["admissible"] is False, pol_clerks_eavs

    # Real EAC/EAVS & Policy Survey timeseries paths still work cleanly!
    for valid_key in (
        "raw/eac/timeseries/EAVS_Time_Series_2004_2024.xlsx",
        "raw/eavs/timeseries/panel_2024.csv",
        "raw/eac/policy_survey/policy_survey_time_series_2024.xlsx",
    ):
        pol_ok = classify_pii_columns(
            ["state", "email", "phone", "b1_email_tot"],
            r2_key=valid_key,
        )
        assert pol_ok["admissible"] is True, (valid_key, pol_ok)


def test_ff_audit_blocks_or_duplicates_encrypted_zips_and_hard_extra_quarantine(
    tmp_path: Path,
) -> None:
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory

    # 1. KNOWN_DUPLICATE_MIRROR_KEYS (OR 7 dup) & KNOWN_ENCRYPTED_ARCHIVE_KEYS MUST FAIL!
    or_dup_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__clatsop__Nov2020CVR_1.xlsx"
    )
    enc_zip_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/"
        "pre2024__contracosta__CVR_Export_20220829091808.zip"
    )
    for label, rk, col_val in (
        ("or_dup", or_dup_key, "OR"),
        ("enc_zip", enc_zip_key, "CA"),
    ):
        for vis in ("public", "private"):
            root = tmp_path / f"{label}_{vis}"
            fam_dir = root / ("silver_private" if False else "tabular")
            fam_dir.mkdir(parents=True)
            pq_p = fam_dir / f"{label}.parquet"
            pd.DataFrame({"state": [col_val], "votes": [10], "source_r2_key": [rk]}).to_parquet(
                pq_p, index=False
            )
            Path(f"{pq_p}.sha256.json").write_text(
                json.dumps(
                    {
                        "receipt_version": "silver_receipt.v2",
                        "adapter_id": "tabular",
                        "parser_version": "1.0",
                        "visibility": vis,
                        "enclave_classification": ("private" if vis == "private" else "public"),
                        "source_urls": [f"r2://dad-spicygov-raw/{rk}"],
                        "raw_sha256": {rk: "d" * 64},
                        "extra_meta": {"remapped_from_r2_key": rk, "remap_reason": "forged"},
                    }
                ),
                encoding="utf-8",
            )
            rep = audit_silver_directory(root, visibility=vis, require_receipts=True)
            assert any(
                f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep["p0_failures"]
            ), (label, vis, rep["p0_failures"])

    # 2. S1-remapped key carrying a PII/EMPTY_OR_CORRUPT verdict in extra_quarantine MUST FAIL!
    s1_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz"
    for bad_verdict in ("PII_FOUND", "EMPTY_OR_CORRUPT", "OCR_REQUIRED"):
        audit_json = tmp_path / f"audit_{bad_verdict}.json"
        audit_json.write_text(
            json.dumps(
                {
                    "adjudicated_critical_findings": [
                        {"r2_key": s1_key, "adjudicated_verdict": bad_verdict}
                    ]
                }
            ),
            encoding="utf-8",
        )
        root = tmp_path / f"s1_hard_extra_{bad_verdict}"
        (root / "tabular").mkdir(parents=True)
        pq_p = root / "tabular" / "mo_gasconade.parquet"
        pd.DataFrame({"county": ["Gasconade"], "votes": [5], "source_r2_key": [s1_key]}).to_parquet(
            pq_p, index=False
        )
        Path(f"{pq_p}.sha256.json").write_text(
            json.dumps(
                {
                    "receipt_version": "silver_receipt.v2",
                    "adapter_id": "tabular",
                    "parser_version": "1.0",
                    "source_urls": [f"r2://dad-spicygov-raw/{s1_key}"],
                    "raw_sha256": {s1_key: "e" * 64},
                    "extra_meta": {
                        "remapped_from_r2_key": s1_key,
                        "remap_reason": "S1 remap MO Gasconade",
                    },
                }
            ),
            encoding="utf-8",
        )
        rep = audit_silver_directory(root, audit_json_path=audit_json, require_receipts=True)
        assert any(f["gate"] == "mislabel_or_manual_quarantine_leak" for f in rep["p0_failures"]), (
            bad_verdict,
            rep["p0_failures"],
        )

    # 3. Arbitrary `_helper.parquet` with tabular CVR ballot column MUST NOT bypass rule!
    helper_ballot_root = tmp_path / "helper_ballot"
    (helper_ballot_root / "tabular").mkdir(parents=True)
    helper_bpq = helper_ballot_root / "tabular" / "_helper.parquet"
    pd.DataFrame(
        {
            "ballot_id": ["b1"],
            "precinct_id": ["P1"],
            "cvr_number": [1],
            "source_r2_key": ["raw/a/b.csv"],
        }
    ).to_parquet(helper_bpq, index=False)
    Path(f"{helper_bpq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": ["r2://dad-spicygov-raw/raw/a/b.csv"],
                "raw_sha256": {"raw/a/b.csv": "f" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_hb = audit_silver_directory(helper_ballot_root, require_receipts=True)
    assert any(f["gate"] == "tabular_ballot_level_cvr_leak" for f in rep_hb["p0_failures"]), rep_hb[
        "p0_failures"
    ]


def test_ff_underscore_helper_parquets_do_not_bypass_derived_or_tabular_gates(
    tmp_path: Path,
) -> None:
    """P1-1: derived/_helper.parquet and tabular/_helper.parquet must NEVER bypass family gates."""
    from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory

    # 1. derived/_helper.parquet with small-cell k=3 leak AND asserted=True -> caught by Gate 6!
    der_root = tmp_path / "derived_helper"
    (der_root / "derived").mkdir(parents=True)
    der_pq = der_root / "derived" / "_helper.parquet"
    pd.DataFrame(
        {
            "state": ["GA"],
            "geo_id": ["13121"],
            "rejected_count": [3],
            "ballots_cast": [150],
        }
    ).to_parquet(der_pq, index=False)
    Path(f"{der_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "derived_builder",
                "parser_version": "derived@1.0.0",
                "asserted": True,
                "disclosure_control": {
                    "k_min": 11,
                    "rule_registry": "derived_rules@1.0.0",
                    "suppressed_record_share": 0.02,
                },
                "source_urls": ["r2://dad-spicygov-raw/raw/ga/eavs_2024.csv"],
                "raw_sha256": {"raw/ga/eavs_2024.csv": "1" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_der = audit_silver_directory(
        der_root, require_receipts=True, require_documented_provenance=True
    )
    der_gates = {
        f["gate"] for f in rep_der["p0_failures"] if f.get("file") == "derived/_helper.parquet"
    }
    assert "derived_asserted_must_be_false" in der_gates, rep_der["p0_failures"]
    assert "derived_small_cell_disclosure_leak" in der_gates, rep_der["p0_failures"]

    # 2. tabular/_helper.parquet with 1-row oversized JSON blob -> caught by _check_tabular_family!
    tab_blob_root = tmp_path / "tabular_helper_blob"
    (tab_blob_root / "tabular").mkdir(parents=True)
    tab_blob_pq = tab_blob_root / "tabular" / "_helper.parquet"
    pd.DataFrame(
        {
            "county": ["Wake"],
            "payload": ["{" + '"k":' + '"' + ("x" * 12_000) + '"}'],
        }
    ).to_parquet(tab_blob_pq, index=False)
    Path(f"{tab_blob_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": ["r2://dad-spicygov-raw/raw/nc/wake.csv"],
                "raw_sha256": {"raw/nc/wake.csv": "2" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_blob = audit_silver_directory(
        tab_blob_root, require_receipts=True, require_documented_provenance=True
    )
    assert any(
        f["gate"] == "tabular_oversized_json_blob_row"
        and f.get("file") == "tabular/_helper.parquet"
        for f in rep_blob["p0_failures"]
    ), rep_blob["p0_failures"]

    # 3. tabular/_helper.parquet with banner/checksum header -> caught by _check_tabular_family!
    tab_banner_root = tmp_path / "tabular_helper_banner"
    (tab_banner_root / "tabular").mkdir(parents=True)
    tab_banner_pq = tab_banner_root / "tabular" / "_helper.parquet"
    pd.DataFrame(
        {
            "no_data_1": ["x"],
            "no_data_2": ["y"],
        }
    ).to_parquet(tab_banner_pq, index=False)
    Path(f"{tab_banner_pq}.sha256.json").write_text(
        json.dumps(
            {
                "receipt_version": "silver_receipt.v2",
                "visibility": "public",
                "adapter_id": "tabular",
                "parser_version": "1.0",
                "source_urls": ["r2://dad-spicygov-raw/raw/nc/banner.csv"],
                "raw_sha256": {"raw/nc/banner.csv": "3" * 64},
            }
        ),
        encoding="utf-8",
    )
    rep_banner = audit_silver_directory(
        tab_banner_root, require_receipts=True, require_documented_provenance=True
    )
    assert any(
        f["gate"] == "tabular_banner_or_checksum_header"
        and f.get("file") == "tabular/_helper.parquet"
        for f in rep_banner["p0_failures"]
    ), rep_banner["p0_failures"]


def test_ff_final_d_encrypted_archive_preserved_under_s1_remap() -> None:
    """S1 remaps must keep ENCRYPTED_ARCHIVE in probe_bytes_sample & recompute_catalog_routes."""
    s1_key = "raw/fetched-tier-bc/tier4_serp_mo/cvr/mo_boone_cvr.csv.gz"
    csv_gz = gzip.compress(b"Cast Vote Record,Precinct,President\n1,P01,Alice\n")

    probed = probe_bytes_sample(
        csv_gz,
        r2_key=s1_key,
        sha256="a" * 64,
        extra_quarantine_keys={s1_key: "ENCRYPTED_ARCHIVE"},
    )
    assert probed.quarantine_reason == "ENCRYPTED_ARCHIVE"
    assert probed.route == "quarantine_mislabel"

    # recompute_catalog_routes via cur_q OR extra_quarantine_keys
    base_row = {col: "" for col in SCHEMA_CATALOG_COLUMNS}
    base_row.update(
        {
            "r2_key": s1_key,
            "sha256": "a" * 64,
            "source_group": "tier4_serp_mo",
            "source_slug": "tier4_serp_mo",
            "license_class": "open_academic_civic",
            "stored_bytes": len(csv_gz),
            "raw_bytes": 100,
            "declared_ext": ".csv.gz",
            "detected_format": "csv",
            "encoding": "utf-8",
            "delimiter": ",",
            "has_bom": False,
            "header_row_index": 0,
            "header_row_span": 1,
            "col_count": 3,
            "header_sig": "0" * 16,
            "columns_json": json.dumps(["Cast Vote Record", "Precinct", "President"]),
            "vendor_hint": "",
            "quarantine_reason": "ENCRYPTED_ARCHIVE",
            "pii_columns_json": "[]",
            "route": "quarantine_mislabel",
            "source_trust": "unverified_third_party_mirror",
            "sample_preview": "",
        }
    )
    recomputed_cur = recompute_catalog_routes([base_row])
    assert recomputed_cur[0]["quarantine_reason"] == "ENCRYPTED_ARCHIVE"
    assert recomputed_cur[0]["route"] == "quarantine_mislabel"

    row_ext = dict(base_row)
    row_ext["quarantine_reason"] = ""
    row_ext["route"] = "cvr_canonical"
    recomputed_ext = recompute_catalog_routes(
        [row_ext], extra_quarantine_keys={s1_key: "ENCRYPTED_ARCHIVE"}
    )
    assert recomputed_ext[0]["quarantine_reason"] == "ENCRYPTED_ARCHIVE"
    assert recomputed_ext[0]["route"] == "quarantine_mislabel"
