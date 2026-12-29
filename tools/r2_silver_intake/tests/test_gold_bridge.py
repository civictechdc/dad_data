"""Tests for shared Silver-to-Gold bridge: trust normalization, geo resolution, and CVR dedup."""

from __future__ import annotations

import pandas as pd
import pytest

from r2_silver_intake.cli.normalize_r2_chunked import (
    _infer_source_trust as chunked_infer_source_trust,
)
from r2_silver_intake.intake import (
    VALID_RESIDUAL_MODES,
    VALID_SOURCE_TRUST_VALUES,
    classify_residual_reporting_mode,
    enforce_trust_reconciliation,
    infer_source_trust,
    is_partial_cvr_coverage,
    load_default_county_crosswalk,
    normalize_trust_columns,
    resolve_silver_geo,
    select_canonical_cvr_keys,
)
from r2_silver_intake.intake.adapters.archive_unpacker import (
    _resolve_clarity_unit_fields,
    parse_clarity_detail_txt,
    parse_clarity_detail_xls,
)
from r2_silver_intake.intake.adapters.enr import _infer_jurisdiction_level
from r2_silver_intake.intake.adapters.tabular import read_stata_dta_safe
from r2_silver_intake.intake.schema_probe import _infer_source_trust as probe_infer_source_trust


def test_infer_source_trust_demotes_mirrors_and_academic_sources() -> None:
    mirror_keys = [
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__boulder__cvr.csv.gz",
        "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_marin_2024_cvr.zip",
        "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_bartow_2024_cvr.csv",
        (
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/ca/cvr_rcv_mirror/"
            "rcv_report_CA_sfo_2024_11.tar.xz"
        ),
        (
            "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
            "allegheny_2020g__AlleghenyCVRPresident.csv.gz"
        ),
        "raw/fetched-tier-bc/tier29c_mirrors_cloud_cvr/co/co_boulder_2020_cvr.xlsx",
        "raw/fetched-tier-bc/tier29e_final_pickups/ga/vdb_Georgia_2024_Catoosa_CatoosaCVR.csv.gz",
        "raw/fetched-tier-bc/tier29e_final_pickups/co/vdb_Colorado_Clear_Creek_CVR.csv.gz",
        "raw/custom/vdb_orphan_export.csv.gz",
    ]
    for key in mirror_keys:
        assert infer_source_trust(key) == "unverified_third_party_mirror", key
        # Must demote stale official_or_primary stamps!
        assert (
            infer_source_trust(key, existing_trust="official_or_primary")
            == "unverified_third_party_mirror"
        ), key
        assert probe_infer_source_trust(key, "") == "unverified_third_party_mirror", key
        assert (
            chunked_infer_source_trust(key, "", "official_or_primary")
            == "unverified_third_party_mirror"
        ), key

    # Direct official pickups in tier29e_final_pickups stay official unless mirror-tagged.
    assert (
        infer_source_trust("raw/fetched-tier-bc/tier29e_final_pickups/ca/eldorado_2024g_cvr.csv.gz")
        == "official_or_primary"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier29e_final_pickups/nh/nh_2026_ge_ballots_cast.xlsx"
        )
        == "official_or_primary"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv"
        )
        == "official_or_primary"
    )

    civic_keys = [
        (
            "raw/fetched-tier-bc/academic_catalog/democracy_fund_voter_study_group/"
            "nationscape/Nationscape-User-Guide-2021Dec.pdf",
            "pdf_reports",
        ),
        ("raw/openelections/2026/general_precinct.csv", ""),
        ("raw/medsl/2024_returns.csv", ""),
        ("raw/fairvote/rcv_summary.csv", ""),
        ("raw/rdh/precincts_2024.zip", ""),
        ("raw/census/pl_2020.zip", ""),
        ("raw/eac/eavs_2024.csv", ""),
        ("raw/local_browser_harvest/mit_epi/epi_indicators-all_years.csv", ""),
        ("raw/harvard_dataverse/election_replication.csv", ""),
    ]
    for key, sg in civic_keys:
        assert (
            infer_source_trust(key, existing_trust="official_or_primary", source_group=sg)
            == "civic_or_academic_reference"
        ), key

    # Legacy non-enum trust maps cleanly to civic_or_academic_reference.
    assert (
        infer_source_trust("raw/misc/study.dta", existing_trust="academic_or_research")
        == "civic_or_academic_reference"
    )
    # Word-boundary protection: "commit", "permit", "smith", "beach", "third", "hardware".
    for benign in (
        "raw/state/commission_minutes_2024.pdf",
        "raw/state/palm_beach_2024_cvr.csv",
        "raw/state/smith_county_tx_2024_cvr.csv",
        "raw/state/hardware_audit_third_round.csv",
    ):
        assert infer_source_trust(benign) == "official_or_primary", benign

    # Default parameter on read_stata_dta_safe uses valid ODCS enum value.
    import inspect

    assert (
        inspect.signature(read_stata_dta_safe).parameters["source_trust"].default
        in VALID_SOURCE_TRUST_VALUES
    )
    assert (
        inspect.signature(read_stata_dta_safe).parameters["source_trust"].default
        == "civic_or_academic_reference"
    )


def test_enforce_reconciliation_and_normalize_trust_columns() -> None:
    assert enforce_trust_reconciliation("unverified_third_party_mirror", True) is False
    assert enforce_trust_reconciliation("unverified_third_party_mirror", False) is False
    assert enforce_trust_reconciliation("official_or_primary", True) is True
    assert enforce_trust_reconciliation("civic_or_academic_reference", True) is True

    df = pd.DataFrame(
        [
            {
                "source_r2_key": (
                    "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_bartow_2024_cvr.csv"
                ),
                "source_group": "tier4_serp_ga",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": True,
            },
            {
                "source_r2_key": "raw/misc/study_table.dta",
                "source_group": "research",
                "source_trust": "academic_or_research",
                "reconciled_vs_official": True,
            },
            {
                "source_r2_key": (
                    "raw/fetched-tier-bc/tier29e_final_pickups/ca/eldorado_2024g_cvr.csv.gz"
                ),
                "source_group": "tier29e_final_pickups",
                "source_trust": "official_or_primary",
                "reconciled_vs_official": True,
            },
        ]
    )
    out = normalize_trust_columns(df)
    assert set(out["source_trust"]).issubset(VALID_SOURCE_TRUST_VALUES)
    assert list(out["source_trust"]) == [
        "unverified_third_party_mirror",
        "civic_or_academic_reference",
        "official_or_primary",
    ]
    assert list(out["reconciled_vs_official"]) == [False, True, True]


def test_offline_county_crosswalk_and_resolve_silver_geo() -> None:
    lookup, labels = load_default_county_crosswalk()
    assert len(lookup) == 3235
    assert lookup[("GA", "THOMAS")] == "13275"
    assert lookup[("MO", "GASCONADE")] == "29073"
    assert lookup[("CA", "SAN FRANCISCO")] == "06075"
    assert lookup[("MN", "HENNEPIN")] == "27053"
    assert lookup[("TX", "DALLAS")] == "48113"
    assert lookup[("PA", "ALLEGHENY")] == "42003"
    assert lookup[("CT", "CAPITOL")] == "09110"
    assert labels["13275"] == "Thomas County, GA"

    # 1. Misfiled path override: IL Adams -> GA Thomas 13275.
    res_thomas = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/il/"
        "adams__Thomas_County_GA_CVR.csv.gz"
    )
    assert res_thomas.state_abbr == "GA"
    assert res_thomas.county_fips_2022 == "13275"
    assert res_thomas.geo_code == "13275"
    assert res_thomas.election_year == 2020
    assert res_thomas.election_type == "general"

    # 2. Oracle remap: DC xyz.csv.gz -> MO Gasconade 29073.
    res_gasc = resolve_silver_geo("raw/fetched-tier-bc/votedatabase_cvr_mirror/dc/xyz.csv.gz")
    assert res_gasc.state_abbr == "MO"
    assert res_gasc.county_fips_2022 == "29073"
    assert res_gasc.geo_code == "29073"
    assert res_gasc.election_year == 2024
    assert res_gasc.election_type == "primary"

    # 3. Special jurisdictions: NYC, SF, Minneapolis, statewide AK.
    res_nyc = resolve_silver_geo(
        "raw/fetched-tier-bc/tier21c_cvr_in_counties/ny/cvr_rcv_mirror/rcv_report_NY_nyc_2021_06.tar.xz"
    )
    assert res_nyc.geo_grain == "multi_county_city"
    assert res_nyc.geo_code == "NYC"
    assert res_nyc.state_abbr == "NY"
    assert res_nyc.county_fips_2022 is None

    res_sf = resolve_silver_geo(
        "raw/fetched-tier-bc/tier25a_civera_tail/civera_graphql/ca/san_francisco/"
        "2025-11-04_ev1_sanfranciscoca_PARTIAL_cvr.jsonl.gz"
    )
    assert res_sf.geo_grain == "county"
    assert res_sf.geo_code == "06075"
    assert res_sf.county_fips_2022 == "06075"
    assert res_sf.state_abbr == "CA"

    res_mpls = resolve_silver_geo(
        "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
        "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv",
        jurisdiction_name="City of Minneapolis",
    )
    assert res_mpls.geo_grain == "city"
    assert res_mpls.geo_code == "CITY:2743000"
    assert res_mpls.county_fips_2022 == "27053"
    assert res_mpls.cd_geoid == "2705"
    assert res_mpls.state_abbr == "MN"

    res_ak = resolve_silver_geo("raw/fetched-tier-bc/ak/ak_2026_general_cvr.zip")
    assert res_ak.geo_grain == "state"
    assert res_ak.geo_code == "STATE:AK"
    assert res_ak.state_abbr == "AK"
    assert res_ak.county_fips_2022 is None
    assert res_ak.election_year == 2026
    assert res_ak.election_type == "general"

    # 4. GA election_label parsing + state-only jurisdiction_name recovery.
    res_appling = resolve_silver_geo(
        "raw/fetched-tier-bc/tier29e_final_pickups/ga/vdb_Georgia_2024_Appling_cvr.csv.gz",
        election_label="Appling 2024 11 05 Gen",
        jurisdiction_name="GA",
    )
    assert res_appling.geo_code == "13001"
    assert res_appling.election_year == 2024
    assert res_appling.election_type == "general"

    res_fayette_prim = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2022_cvr.csv",
        election_label="Fayette 2022 05 24 Gen Prim",
        jurisdiction_name="",
    )
    assert res_fayette_prim.geo_code == "13113"
    assert res_fayette_prim.election_year == 2022
    assert res_fayette_prim.election_type == "primary"

    # 5. State-only jurisdiction_name with Civera/VDB/tier4 paths.
    res_elpaso = resolve_silver_geo(
        "raw/fetched-tier-bc/tier25a_civera_tail/civera_graphql/co/el_paso/"
        "2024-06-25_ev2_elpasoco_cvr.jsonl.gz",
        jurisdiction_name="CO",
    )
    assert res_elpaso.geo_code == "08041"
    assert res_elpaso.state_abbr == "CO"
    assert res_elpaso.election_year == 2024

    res_clark = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr_Clark_2024.zip",
        jurisdiction_name="NV",
    )
    assert res_clark.geo_code == "32003"
    assert res_clark.election_year == 2024
    assert res_clark.election_type == "general"

    # 6. Custom county_lookup override works offline.
    res_custom = resolve_silver_geo(
        "raw/custom/xx/alpha_2024_gen.csv",
        jurisdiction_name="Alpha",
        state_abbr="GA",
        county_lookup={("GA", "ALPHA"): "13999"},
    )
    assert res_custom.geo_code == "13999"

    # 7. Portland ME must NOT misresolve to Portland OR!
    res_me_portland = resolve_silver_geo(
        "raw/me/portland_2024_general.csv",
        state_abbr="ME",
    )
    assert res_me_portland.state_abbr == "ME"
    assert res_me_portland.geo_code == "STATE:ME"

    # Add explicit tier29e_final_pickups multi-word & compact YYYYMMDD regression checks.
    res_cc = resolve_silver_geo(
        "raw/fetched-tier-bc/tier29e_final_pickups/co/"
        "vdb_Colorado_Clear_Creek_CVR_Export_ClearCreek_2020General.csv.gz"
    )
    assert res_cc.geo_code == "08019"
    assert res_cc.election_year == 2020
    assert res_cc.election_type == "general"

    res_grand = resolve_silver_geo(
        "raw/fetched-tier-bc/tier29e_final_pickups/co/"
        "vdb_Colorado_Grand_Grand_County_CO_CVR_Export_GENERAL_20201113125603"
        ".csv-2022-9-6_23.34.4.csv.gz"
    )
    assert res_grand.geo_code == "08049"
    assert res_grand.election_year == 2020
    assert res_grand.election_type == "general"

    # 8. Unresolved key with no state or geo returns unknown + empty geo_code.
    res_unk = resolve_silver_geo("mystery_file.csv")
    assert res_unk.geo_grain == "unknown"
    assert res_unk.geo_code == ""


def test_mercer_nj_enr_precinct_classification() -> None:
    # Numbered NJ municipality / ward / election district labels classify as "precinct".
    for prec_label in (
        "East Windsor 1",
        "Ewing Twp 10",
        "Hamilton District 05",
        "Trenton North 1",
        "East Windsor Provisional",
        "Precinct 01",
        "Election District 12",
        "Ward 1 District 2",
    ):
        assert _infer_jurisdiction_level(prec_label, state_abbr="NJ") == "precinct", prec_label
        lvl, jname, pname = _resolve_clarity_unit_fields("county", prec_label, "NJ")
        assert (lvl, jname, pname) == ("precinct", "NJ", prec_label), prec_label

    # Explicit Election District / ED / Pct Clarity unit headers classify as precinct.
    for uk in ("Election District", "Voting District", "Pct.", "E.D.", "District"):
        assert _resolve_clarity_unit_fields(uk, "Hamilton 3", "NJ") == (
            "precinct",
            "NJ",
            "Hamilton 3",
        )

    # County totals & legislative districts remain accurately classified.
    assert _infer_jurisdiction_level("Mercer", state_abbr="NJ") == "county"
    assert _infer_jurisdiction_level("House District 12", state_abbr="AK") == "local"
    assert _infer_jurisdiction_level("Senate District 15", state_abbr="NJ") == "county"
    assert _infer_jurisdiction_level("CO", state_abbr="CO") == "statewide"
    assert _resolve_clarity_unit_fields("district", "House District 12", "AK") == (
        "local",
        "House District 12",
        "",
    )

    detail_txt = "\n".join(
        [
            "U.S. President",
            "Vote For 1",
            "                          Alice Demo     Bob Repu",
            "Election District         Total Votes    Total Votes",
            "East Windsor 1            100            80",
            "Ewing Twp 10              200            150",
            "Totals:                   300            230",
        ]
    )
    df = parse_clarity_detail_txt(
        detail_txt,
        source_r2_key="raw/nj/mercer_detail.txt",
        state_abbr="NJ",
    )
    assert not df.empty
    assert set(df["jurisdiction_level"]) == {"precinct"}
    assert set(df["precinct_name"]) == {"East Windsor 1", "Ewing Twp 10"}
    assert set(df["jurisdiction_name"]) == {"NJ"}


def test_partial_coverage_and_residual_reporting_mode() -> None:
    assert is_partial_cvr_coverage(
        "raw/fetched-tier-bc/tier25a_civera_tail/civera_graphql/ca/san_francisco/"
        "2025-11-04_ev1_sanfranciscoca_PARTIAL_cvr.jsonl.gz"
    ) == (True, "filename_partial_marker")
    assert is_partial_cvr_coverage(
        "raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_part2.csv.gz",
        extra_keys=[
            "raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_part3.csv.gz",
            "raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_part8.csv.gz",
        ],
    ) == (True, "dallas_tx_2024g_missing_part1")
    assert is_partial_cvr_coverage(
        "raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_part2.csv.gz",
        extra_keys=["raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_part1.csv.gz"],
    ) == (False, "")

    for fmt in (
        "dominion_csv_4row",
        "dominion_xlsx_4row",
        "clearballot_csv",
        "clearballot_2row_csv",
        "civera_graphql_jsonl",
    ):
        assert (
            classify_residual_reporting_mode(fmt, undervotes=5, overvotes=1, total_votes=10000)
            == "candidate_selections_only"
        )
    assert (
        classify_residual_reporting_mode(
            "ess_cvr_csv",
            "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
            "allegheny_2020g__AlleghenyCVRPresident.csv.gz",
            undervotes=0,
            overvotes=0,
            total_votes=50000,
        )
        == "candidate_selections_only"
    )
    assert (
        classify_residual_reporting_mode(
            "ess_cvr_csv",
            "raw/other/county_2024.csv",
            undervotes=0,
            overvotes=0,
            total_votes=1500,
        )
        == "candidate_selections_only"
    )
    assert (
        classify_residual_reporting_mode(
            "ess_cvr_csv",
            "raw/other/county_2024.csv",
            undervotes=0,
            overvotes=0,
            combined_residual_votes=42,
            total_votes=1500,
        )
        == "combined_residual_only"
    )
    mode = classify_residual_reporting_mode(
        "dominion_json",
        "raw/mi/kent_2024.zip",
        undervotes=120,
        overvotes=15,
        total_votes=50000,
    )
    assert mode == "separable_explicit"
    assert mode in VALID_RESIDUAL_MODES


def test_select_canonical_cvr_keys_two_stage_dedup_and_trust_lanes() -> None:
    entries = [
        # Stage 1 intra-bundle duplicate: raw .xlsx and normalized *__cvr.csv.gz in same bundle.
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/Boulder__CVR_2020.xlsx"
            ),
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_xlsx_4row",
            "row_count": 1000,
            "total_votes": 50000,
        },
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__boulder__cvr.csv.gz"
            ),
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 1000,
            "total_votes": 50000,
        },
        # Stage 2 cross-file duplicate in mirror lane (another mirror bundle for Boulder 2020G).
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/tier29c_mirrors_cloud_cvr/co/co_boulder_2020_cvr.xlsx"
            ),
            "bundle_key": "tier29c_mirrors_cloud_cvr.parquet",
            "vendor_format": "dominion_xlsx_4row",
            "row_count": 900,
            "total_votes": 48000,
        },
        # Separate official lane for Boulder 2020G MUST NOT collide with mirror lane!
        {
            "source_r2_key": "raw/fetched-tier-bc/tier4_serp_co/county_cvr/co_boulder_2020_cvr.zip",
            "bundle_key": "tier4_serp_co.parquet",
            "vendor_format": "dominion_json",
            "row_count": 1200,
            "total_votes": 50000,
            "undervotes": 200,
            "overvotes": 10,
        },
        # Complementary Mercer NJ ballot modes MUST NOT collapse into each other!
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
                "pre2024__mercer__CVR_Export_20221130162429_-_Mercer_Nov_GEN_E-Day_Only.csv.gz"
            ),
            "bundle_key": "votedatabase_cvr_mirror_nj.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 500,
            "total_votes": 20000,
        },
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
                "pre2024__mercer__2022__Mercer_County_NJ_2022_Gen_CVR_Export_20221130161808_-_"
                "Mercer_Nov_GEN_Mail-In_Early_Voting_Provisional_FED.csv.gz"
            ),
            "bundle_key": "votedatabase_cvr_mirror_nj.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 600,
            "total_votes": 25000,
        },
        # Known oracle inner duplicate MUST be excluded.
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr.csv.gz"
            ),
            "bundle_key": "votedatabase_cvr_mirror_nv.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 133247,
            "total_votes": 23947485,
        },
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr_Clark_2024.zip"
            ),
            "bundle_key": "votedatabase_cvr_mirror_nv.parquet",
            "vendor_format": "dominion_json",
            "row_count": 133247,
            "total_votes": 23947485,
            "undervotes": 1000,
            "overvotes": 100,
        },
        # Allegheny PA per-contest files stay distinct.
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
                "allegheny_2020g__AlleghenyCVRPresident.csv.gz"
            ),
            "bundle_key": "tier22c.parquet",
            "vendor_format": "ess_cvr_csv",
            "row_count": 500,
            "total_votes": 700000,
        },
        {
            "source_r2_key": (
                "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
                "allegheny_2020g__AlleghenyCVRAttorneyGeneral.csv.gz"
            ),
            "bundle_key": "tier22c.parquet",
            "vendor_format": "ess_cvr_csv",
            "row_count": 500,
            "total_votes": 680000,
        },
    ]

    decisions = {d.source_r2_key: d for d in select_canonical_cvr_keys(entries)}

    # Stage 1 picks normalized *__cvr.csv.gz over .xlsx inside votedatabase_cvr_mirror_co.
    d_xlsx = decisions["raw/fetched-tier-bc/votedatabase_cvr_mirror/co/Boulder__CVR_2020.xlsx"]
    d_gz = decisions["raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__boulder__cvr.csv.gz"]
    assert d_xlsx.keep is False
    assert d_xlsx.exclusion_reason == "dedup_stage1_intra_bundle"
    assert d_xlsx.canonical_keeper_key == d_gz.source_r2_key
    assert d_gz.keep is True

    # Stage 2 excludes the second mirror bundle while keeping official lane separate.
    d_t29c = decisions["raw/fetched-tier-bc/tier29c_mirrors_cloud_cvr/co/co_boulder_2020_cvr.xlsx"]
    d_off = decisions["raw/fetched-tier-bc/tier4_serp_co/county_cvr/co_boulder_2020_cvr.zip"]
    assert d_t29c.keep is False
    assert d_t29c.exclusion_reason == "dedup_stage2_cross_file"
    assert d_t29c.canonical_keeper_key == d_gz.source_r2_key
    assert d_off.keep is True
    assert d_off.trust_lane == "official"
    assert d_gz.trust_lane == "third_party_mirror"

    # Mercer complementary ballot modes both survive.
    mercer_eday = decisions[
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__mercer__CVR_Export_20221130162429_-_Mercer_Nov_GEN_E-Day_Only.csv.gz"
    ]
    mercer_mail = decisions[
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__mercer__2022__Mercer_County_NJ_2022_Gen_CVR_Export_20221130161808_-_"
        "Mercer_Nov_GEN_Mail-In_Early_Voting_Provisional_FED.csv.gz"
    ]
    assert mercer_eday.keep is True
    assert mercer_mail.keep is True

    # Known oracle inner dup excluded and linked to Clark keeper.
    clark_dup = decisions["raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr.csv.gz"]
    clark_keep = decisions[
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__clark__cvr_Clark_2024.zip"
    ]
    assert clark_dup.keep is False
    assert clark_dup.exclusion_reason == "known_mirror_inner_duplicate"
    assert clark_dup.canonical_keeper_key == clark_keep.source_r2_key
    assert clark_keep.keep is True

    # Allegheny per-contest files stay distinct and candidate_selections_only.
    all_pres = decisions[
        "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
        "allegheny_2020g__AlleghenyCVRPresident.csv.gz"
    ]
    all_ag = decisions[
        "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/"
        "allegheny_2020g__AlleghenyCVRAttorneyGeneral.csv.gz"
    ]
    assert all_pres.keep is True
    assert all_ag.keep is True
    assert all_pres.residual_reporting_mode == "candidate_selections_only"
    assert all_ag.residual_reporting_mode == "candidate_selections_only"

    # Empty input is safe.
    assert select_canonical_cvr_keys([]) == []


@pytest.mark.parametrize(
    ("r2_key", "expected_state", "expected_fips"),
    [
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
            "mclean_not_including_city_of_bloomington__McLean_IL_2022_Primary.csv.gz",
            "IL",
            "17113",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sauk__November2020_CVRs.zip",
            "TX",
            "48441",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Bexar__CVR.csv.gz",
            "TX",
            "48003",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/"
            "pre2024__grand_traverse__Grand_Traverse_Nov_2020_Cast_Vote_Records_File.csv.gz",
            "GA",
            "13113",
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_ga/cvr_mirror/ga_fayette_2024_cvr.csv",
            "GA",
            "13117",
        ),
    ],
)
def test_resolve_silver_geo_misfiling_overrides(
    r2_key: str,
    expected_state: str,
    expected_fips: str,
) -> None:
    res = resolve_silver_geo(r2_key)
    assert res.state_abbr == expected_state
    assert res.county_fips_2022 == expected_fips
    assert res.geo_code == expected_fips


def test_clarity_detail_xls_total_votes_subheader() -> None:
    xml_bytes = (
        b'<?xml version="1.0"?>'
        b'<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"'
        b' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
        b'<Worksheet ss:Name="1"><Table>'
        b"<Row><Cell><Data>U.S. President</Data></Cell></Row>"
        b"<Row><Cell><Data></Data></Cell>"
        b"<Cell><Data>Alice Demo</Data></Cell>"
        b"<Cell><Data>Bob Repu</Data></Cell></Row>"
        b"<Row><Cell><Data>Election District</Data></Cell>"
        b"<Cell><Data>Total Votes</Data></Cell>"
        b"<Cell><Data>Total Votes</Data></Cell></Row>"
        b"<Row><Cell><Data>East Windsor 1</Data></Cell>"
        b"<Cell><Data>100</Data></Cell><Cell><Data>80</Data></Cell></Row>"
        b"<Row><Cell><Data>Totals:</Data></Cell>"
        b"<Cell><Data>100</Data></Cell><Cell><Data>80</Data></Cell></Row>"
        b"</Table></Worksheet></Workbook>"
    )
    df = parse_clarity_detail_xls(
        xml_bytes,
        source_r2_key="raw/nj/mercer_detailxls.xml",
        state_abbr="NJ",
    )
    assert not df.empty
    assert set(df["jurisdiction_level"]) == {"precinct"}
    assert set(df["precinct_name"]) == {"East Windsor 1"}
    assert int(df["votes"].sum()) == 180


def test_pre2024_stripping_cycle_markers_and_ambiguous_guard() -> None:
    # pre2024__ bucket prefix must not hallucinate 2024 as the election year.
    res_boulder = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__boulder__cvr.csv.gz"
    )
    assert res_boulder.geo_code == "08013"
    assert res_boulder.election_year is None
    assert res_boulder.election_type == "unknown"

    res_loudon = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tn/"
        "pre2024__loudon_cty__2020_General_Election_CVRs.xlsx"
    )
    assert res_loudon.geo_code == "47105"
    assert res_loudon.election_year == 2020
    assert res_loudon.election_type == "general"

    # City suffix is preserved while CTY suffix is stripped.
    res_carson = resolve_silver_geo("raw/fetched-tier-bc/nv_2026_cvrs/general/carson_city/CVR.csv")
    assert res_carson.geo_code == "32510"
    assert res_carson.election_year == 2026
    assert res_carson.election_type == "general"

    # Ambiguous undated file outside votedatabase 20xx__ stays unknown.
    res_ambig = resolve_silver_geo("raw/misc/2024_gem_cvr.csv.gz")
    assert res_ambig.election_year == 2024
    assert res_ambig.election_type == "unknown"

    # 14-digit export timestamp in Nov 2026 must not override primary directory label.
    res_nv_prim = resolve_silver_geo(
        "raw/fetched-tier-bc/nv_2026_cvrs/primary/douglas/CVR_Export_20261111111312_1_1_.csv"
    )
    assert res_nv_prim.geo_code == "32005"
    assert res_nv_prim.election_year == 2026
    assert res_nv_prim.election_type == "primary"

    for key, exp_year, exp_type in (
        ("raw/fl/2024PPP_24PPP-Cast-Vote-Records.xlsx", 2024, "primary"),
        ("raw/co/adams_2024pp_cvr.csv.gz", 2024, "primary"),
        ("raw/co/presidential_primary_2024.csv", 2024, "primary"),
        ("raw/co/adams_2021c_cvr.xlsx", 2021, "coordinated"),
        ("raw/co/adams_2024pr_cvr.xlsx", 2024, "primary_runoff"),
        ("raw/wi/county_20falrec_cvr.csv", None, "general"),
        ("raw/ga/ga_export_2020NovGen.json.gz", 2020, "general"),
        ("raw/dc/0cf02100_GE2024_Audit.pdf", 2024, "general"),
        ("raw/nv/clark_26GE_cvr.zip", None, "general"),
        ("raw/ca/madera_20251104_sovc.xlsx", 2025, "general"),
        ("raw/ga/export_nov20_cvr.csv", None, "general"),
        ("raw/wi/2025_Spring_Election_CVR.xlsx", 2025, "municipal"),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nv/2024__washoe__CVR_Export_20241115090358.zip",
            2024,
            "general",
        ),
    ):
        res = resolve_silver_geo(key)
        assert res.election_year == exp_year, key
        assert res.election_type == exp_type, key


@pytest.mark.parametrize(
    ("r2_key", "expected_state", "expected_geo"),
    [
        # County typo aliases verified against counties_2022.json
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/pre2024__bleckly__cvr.csv.gz",
            "GA",
            "13023",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/pre2024__chatooga__cvr.csv.gz",
            "GA",
            "13055",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/pre2024__forsythe__cvr.csv.gz",
            "GA",
            "13117",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/ga/pre2024__glaskcock__cvr.csv.gz",
            "GA",
            "13125",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__tuscawaras__cvr.csv.gz",
            "OH",
            "39157",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__tuscarwaras__cvr.csv.gz",
            "OH",
            "39157",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/pre2024__guadelupe__cvr.csv.gz",
            "TX",
            "48187",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/pre2024__shackleford__cvr.csv.gz",
            "TX",
            "48417",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/pre2024__lacross__cvr.csv.gz",
            "WI",
            "55063",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/pre2024__outgamie__cvr.csv.gz",
            "WI",
            "55087",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__chippewah__cvr.csv.gz",
            "MI",
            "26033",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__dickenson__cvr.csv.gz",
            "MI",
            "26043",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/pre2024__emmett__cvr.csv.gz",
            "MI",
            "26047",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/pre2024__bernallilo__cvr.csv.gz",
            "NM",
            "35001",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/pre2024__chavez__cvr.csv.gz",
            "NM",
            "35005",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/2024__oceans__OceansNJ2024CVR.csv.gz",
            "NJ",
            "34029",
        ),
        # Real-catalog path extraction patterns
        ("raw/fetched-tier-bc/nv_2026_cvrs/general/carson_city/CVR.csv", "NV", "32510"),
        (
            "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/co/adams_2020g_cvr_redacted.zip",
            "CO",
            "08001",
        ),
        ("raw/fetched-tier-bc/tier4_serp_md/cvr_2024g/md_allegany_2024g_cvr.csv.gz", "MD", "24001"),
        ("raw/fetched-tier-bc/tier4_serp_md/cvr_2020g/md_wicomico_2020g_cvr.csv.gz", "MD", "24045"),
        (
            "raw/fetched-tier-bc/tier4_serp_ca/counties/ca_mariposa_2026g_cvr_report.pdf",
            "CA",
            "06043",
        ),
        (
            "raw/fetched-tier-bc/tier22b_cvr_ny_fl_az_mo/fl/bay/2024PPP_24PPP-Cast-Vote-Records.xlsx",
            "FL",
            "12005",
        ),
        (
            "raw/fetched-tier-bc/tier24c_wp_nr_civera_cvr/civera_bulk/az/yuma/2024-11-05_ev1_Modified_CVR_Export_20241116162009.csv.gz",
            "AZ",
            "04027",
        ),
        (
            "raw/fetched-tier-bc/tier24c_wp_nr_civera_cvr/nextrequest/wi/portage/2025_Spring_Election_CVR.xlsx",
            "WI",
            "55097",
        ),
        (
            "raw/fetched-tier-bc/tier26b_cloud_cvr_12st/la/ouachita_2020g_ev_icx_cvr.csv.gz",
            "LA",
            "22073",
        ),
        (
            "raw/fetched-tier-bc/tier27_impossible_filename_hunt/nh/nh_2024_ge_names_on_checklist_v7.xlsx",
            "NH",
            "STATE:NH",
        ),
        (
            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/or/umatilla_2026g_Nov3-2026_Cast_Vote_Record.xlsx",
            "OR",
            "41059",
        ),
        (
            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_nov_gen_CVR_Records.xlsx",
            "TX",
            "48113",
        ),
        (
            "raw/fetched-tier-bc/tier25b_nr_offyear_gis/nextrequest/ca_inyo/55255487_CVR_Export_NOV_2024.1202111104-REDACTED.csv.gz",
            "CA",
            "06027",
        ),
        (
            "raw/fetched-tier-bc/tier29e_final_pickups/ga/vdb_Georgia_2024_GA_ENR_Precinct_McDuffie.csv.gz",
            "GA",
            "13189",
        ),
        (
            "raw/fetched-tier-bc/tier29e_final_pickups/ga/vdb_Georgia_Sutter_CvrExport_66.json.gz",
            "GA",
            "STATE:GA",
        ),
        ("raw/fetched-tier-bc/tier2_nv/washoe_2022_general_cvr.csv.gz", "NV", "32031"),
        (
            "raw/fetched-tier-bc/tier12_chrome_beta/tx_parker_clarity/tx_parker_110773_detailxml.zip",
            "TX",
            "48367",
        ),
        (
            "raw/fetched-tier-bc/tier24a_offyear_law_fec/nj_2025_clarity/burlington_125216_detailxml.zip",
            "NJ",
            "34005",
        ),
        (
            "raw/fetched-tier-bc/tier26a_cloud_unicorns/az07_2025/pinal/az07_pinal_detailxml.zip",
            "AZ",
            "04021",
        ),
        ("raw/fetched-tier-bc/tier14_greedy_wave5/ar_pulaski_wp/summary.pdf", "AR", "05119"),
        (
            "raw/fetched-tier-bc/tier14_greedy_wave5/ar_faulkner_wp/2316fa_11.5.24-Election-Summary-Official.pdf",
            "AR",
            "05045",
        ),
        (
            "raw/fetched-tier-bc/tier18_greedy_audits/r1_de_post_election_audits/00ba4240_2024_Primary.pdf",
            "DE",
            "STATE:DE",
        ),
        (
            "raw/fetched-tier-bc/tier18_greedy_audits/r2_ct_uconn/0b376a08_VC-TechAudits.pdf",
            "CT",
            "STATE:CT",
        ),
        (
            "raw/fetched-tier-bc/tier19_audits_counties/dc_dcboe_recovered/0cf02100_GE2024_Results.pdf",
            "DC",
            "11001",
        ),
        (
            "raw/fetched-tier-bc/tier19_final_retries_cvr/ok_post_election_audits/audit.pdf",
            "OK",
            "STATE:OK",
        ),
        (
            "raw/tier-bc-harvests/w5_expansion/5b_policy_surveys_dv/raw/"
            "acad_dataverse_hidden_election_colls/rcv_seq/"
            "PortlandME_20210608_CharterCommission_tab1.tab",
            "ME",
            "CITY:2360545",
        ),
    ],
)
def test_real_catalog_geo_patterns_and_aliases(
    r2_key: str,
    expected_state: str,
    expected_geo: str,
) -> None:
    res = resolve_silver_geo(r2_key)
    assert res.state_abbr == expected_state
    assert res.geo_code == expected_geo


def test_dataverse_trust_and_stage1_multi_year_guard() -> None:
    assert (
        infer_source_trust(
            "companions-cache/eavs_big_harvests/w5_expansion/5b_policy_surveys_dv/"
            "cspp_state_policy.parquet",
            existing_trust="official_or_primary",
        )
        == "civic_or_academic_reference"
    )
    assert (
        infer_source_trust(
            "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/"
            "dv_2024_blockgroup_voting.parquet",
            existing_trust="official_or_primary",
        )
        == "civic_or_academic_reference"
    )
    assert (
        infer_source_trust(
            "companions-cache/eavs_big_harvests/w5_expansion/5h_tier2_enrichment/"
            "eac_hava_grants_state_funding.parquet"
        )
        == "civic_or_academic_reference"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv"
        )
        == "official_or_primary"
    )

    # Multi-year county in same bundle must NOT fold an undated *__cvr.csv.gz unless
    # (row_count, total_votes) uniquely matches one dated sibling.
    b20 = "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/Boulder__CVR_2020.xlsx"
    b22 = "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/Boulder__CVR_2022.xlsx"
    bgz = "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__boulder__cvr.csv.gz"
    entries_ambig = [
        {
            "source_r2_key": b20,
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_xlsx_4row",
            "row_count": 100,
            "total_votes": 5000,
        },
        {
            "source_r2_key": b22,
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_xlsx_4row",
            "row_count": 110,
            "total_votes": 5500,
        },
        {
            "source_r2_key": bgz,
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 120,
            "total_votes": 6000,
        },
    ]
    decs_ambig = {d.source_r2_key: d for d in select_canonical_cvr_keys(entries_ambig)}
    assert all(d.keep for d in decs_ambig.values())

    # Unique (row_count, total_votes) match folds cleanly into the matching year only.
    entries_match = [
        *entries_ambig[:2],
        {
            "source_r2_key": bgz,
            "bundle_key": "votedatabase_cvr_mirror_co.parquet",
            "vendor_format": "dominion_csv_4row",
            "row_count": 100,
            "total_votes": 5000,
        },
    ]
    decs_match = {d.source_r2_key: d for d in select_canonical_cvr_keys(entries_match)}
    assert decs_match[b20].keep is False
    assert decs_match[b20].exclusion_reason == "dedup_stage1_intra_bundle"
    assert decs_match[b20].canonical_keeper_key == bgz
    assert decs_match[b22].keep is True
    assert decs_match[bgz].keep is True


def test_review_fixes_geo_regexes_santa_fe_and_trust() -> None:
    # P0 #1: Underscored multi-word, UT abbreviations, VDB 20xx single-underscore & 2022 primaries.
    for key, exp_state, exp_geo in (
        (
            "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/ut/ut_box_elder_2026p_public_cvr.xlsx",
            "UT",
            "49003",
        ),
        (
            "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/ut/ut_beaver_2026p_public_cvr.xlsx",
            "UT",
            "49001",
        ),
        (
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/ut/cvr_official/ut_slco_2026_general_cvr.csv.gz",
            "UT",
            "49035",
        ),
        (
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/ut/cvr_official/ut_washco_20251104_public_cvr.xlsx",
            "UT",
            "49053",
        ),
        ("raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/2024_brevard_cvr.csv.gz", "FL", "12009"),
        ("raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_marin_cvr.csv.gz", "CA", "06041"),
        ("raw/fetched-tier-bc/votedatabase_cvr_mirror/co/2024_el_paso_cvr.csv.gz", "CO", "08041"),
        ("raw/fetched-tier-bc/votedatabase_cvr_mirror/id/2024_gem_cvr.csv.gz", "ID", "16045"),
        ("raw/fetched-tier-bc/votedatabase_cvr_mirror/id/2024_kootenai_cvr.csv.gz", "ID", "16055"),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/co/Boulder_CO_22_Primary.csv.gz",
            "CO",
            "08013",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/co/Baca_Primary_2022_CVR_Export_20220708110704.csv-2022-8-5_22.8.5.csv.gz",
            "CO",
            "08009",
        ),
        # P1 #5: Santa Fe county vs nm_saf city
        (
            "raw/fetched-tier-bc/tier5_county_nm/nm_santafe_sos_2026_absentee_docs.pdf",
            "NM",
            "35049",
        ),
        (
            "raw/fetched-tier-bc/tier18_greedy_polls/nm_santafe_kml/nm_santafe_drop_boxes.kml.gz",
            "NM",
            "35049",
        ),
        (
            "raw/fetched-tier-bc/tier24c_wp_nr_civera_cvr/civera_graphql/nm/santa_fe/2024-11-05_ev3_santafenm_cvr.jsonl.gz",
            "NM",
            "35049",
        ),
        (
            "raw/fetched-tier-bc/tier21c_cvr_in_counties/nm/cvr_rcv_mirror/rcv_report_NM_saf_2018_03.tar.xz",
            "NM",
            "CITY:3570500",
        ),
    ):
        res = resolve_silver_geo(key)
        assert (res.state_abbr, res.geo_code) == (exp_state, exp_geo), key

    # Clock time _03_06_PM must not override 11-03-2020 election date.
    res_elbert = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/"
        "pre2024__elbert__elbert-general-11-03-2020-report-11-16-2020_03_06_PM.xlsx"
    )
    assert res_elbert.election_date == "2020-11-03"

    # Export date after export_ must not be mistaken for election_date.
    res_marin = resolve_silver_geo(
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_marin_cvr_export_20241205.zip"
    )
    assert res_marin.election_date == ""

    # P1 #4: Dataverse/VEST/ALARM/round2/acad_ civic trust + az_phoenix_mirror + mpls carve-out.
    for key in (
        "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/alarm_census_vest_2020/al_2020_vtd.csv",
        "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/alarm_fifty_states_docs/README.md",
        "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round2_wayback_and_faculty/shadowdocketdata_official/data.csv",
        "companions-cache/eavs_big_harvests/w5_expansion/5e_precinct_gis/acad_vest_precincts/vest_2020_precinct_returns_centroids.parquet",
        "raw/fetched-tier-bc/p2/w7d_wait_tenex/ri_2018_ds200_scanner_calibration/dataverse.unc.edu_d01f0c12f6.dat",
    ):
        assert (
            infer_source_trust(key, existing_trust="official_or_primary")
            == "civic_or_academic_reference"
        ), key

    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier11_highroi_az2024/az_phoenix_mirror_2024_final_official_summary.pdf",
            existing_trust="official_or_primary",
        )
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv"
        )
        == "official_or_primary"
    )


def test_all_us_counties_never_classify_as_precinct() -> None:
    import json
    from pathlib import Path

    counties_path = (
        Path(__file__).resolve().parent.parent
        / "r2_silver_intake"
        / "intake"
        / "data"
        / "counties_2022.json"
    )
    entries = json.loads(counties_path.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == 3235
    for st, ck, _fips, label in entries:
        for variant in (label, label.replace(" County", ""), ck):
            assert _infer_jurisdiction_level(variant, state_abbr=st) != "precinct", (st, variant)
    assert _infer_jurisdiction_level("Ward", state_abbr="ND") == "county"
    assert _infer_jurisdiction_level("Ward County", state_abbr="TX") == "county"
    assert _resolve_clarity_unit_fields("County", "Ward", "TX") == ("county", "Ward", "")


def test_review_fixes_dedup_guards_scopes_dates_and_shards() -> None:
    p_mpls = (
        "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/"
        "round1_open_mirrors/minneapolis_official_cvr/"
    )
    p_vdb = "raw/fetched-tier-bc/votedatabase_cvr_mirror/"
    p_civ = "raw/fetched-tier-bc/tier25a_civera_tail/civera_graphql/tx/tarrant/"
    p_mke = "raw/fetched-tier-bc/tier25b_nr_offyear_gis/wi_2025s/milwaukee/"
    p_pueblo = "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/co/"
    entries = [
        # Distinct unresolved state_fallback counties must NEVER collapse each other.
        {"source_r2_key": "raw/misc/ut/alpha_2026_cvr.csv", "bundle_key": "b1"},
        {"source_r2_key": "raw/misc/ut/beta_2026_cvr.csv", "bundle_key": "b2"},
        # Minneapolis per-contest CVRs & Final-RCV stay distinct.
        {"source_r2_key": f"{p_mpls}2009/2009-Council-Ward-1-CVR.xls", "bundle_key": "mpls"},
        {"source_r2_key": f"{p_mpls}2009/2009-Council-Ward-1-Final-RCV.xls", "bundle_key": "mpls"},
        {"source_r2_key": f"{p_mpls}2025/2025-Mayor-Cast-Vote-Record.csv", "bundle_key": "mpls"},
        {"source_r2_key": f"{p_mpls}2025/2025-BET-Cast-Vote-Record.csv", "bundle_key": "mpls"},
        # MI per-contest files stay distinct.
        {"source_r2_key": f"{p_vdb}mi/pre2024__chippewah__CVRHR1.csv.gz", "bundle_key": "mi"},
        {
            "source_r2_key": f"{p_vdb}mi/pre2024__chippewah__CVRPresidential.csv.gz",
            "bundle_key": "mi",
        },
        {"source_r2_key": f"{p_vdb}mi/pre2024__chippewah__CVRSenate.csv.gz", "bundle_key": "mi"},
        # Civera distinct election dates stay distinct.
        {"source_r2_key": f"{p_civ}2024-03-05_ev2_tarranttx_cvr.jsonl.gz", "bundle_key": "civ"},
        {"source_r2_key": f"{p_civ}2024-05-04_ev6_tarranttx_cvr.jsonl.gz", "bundle_key": "civ"},
        # Bergen base + _-_1..2 + ballot_review10..11 all stay distinct.
        {
            "source_r2_key": f"{p_vdb}nj/pre2024__bergen__Bergen_2020_General_CVR_export.xlsx",
            "bundle_key": "nj",
        },
        {
            "source_r2_key": f"{p_vdb}nj/pre2024__bergen__Bergen_2020_General_CVR_export_-_1.xlsx",
            "bundle_key": "nj",
        },
        {
            "source_r2_key": f"{p_vdb}nj/pre2024__bergen__Bergen_2020_General_CVR_export_-_2.xlsx",
            "bundle_key": "nj",
        },
        {
            "source_r2_key": (
                f"{p_vdb}nj/pre2024__bergen__Bergen_2020_General_ballot_review10.csv.gz"
            ),
            "bundle_key": "nj",
        },
        {
            "source_r2_key": (
                f"{p_vdb}nj/pre2024__bergen__Bergen_2020_General_ballot_review11.csv.gz"
            ),
            "bundle_key": "nj",
        },
        # DE ballot_review & export1..2 stay distinct.
        {"source_r2_key": f"{p_vdb}de/all_ge2020_ballot_review_csv.tar.gz", "bundle_key": "de"},
        {"source_r2_key": f"{p_vdb}de/all_ge2020_cvr_export1.csv.gz", "bundle_key": "de"},
        {"source_r2_key": f"{p_vdb}de/all_ge2020_cvr_export2.csv.gz", "bundle_key": "de"},
        # pre2024__ must NEVER fold into a 2024 sibling.
        {"source_r2_key": f"{p_vdb}oh/pre2024__monroe__cvr.csv.gz", "bundle_key": "oh"},
        {"source_r2_key": f"{p_vdb}oh/2024__monroe__cvr.csv.gz", "bundle_key": "oh"},
        # Hyphenated 1-of-4 / 4-of-4, CG49 / CG50, Sauk feb/apr/aug, and distinct artifact scopes.
        {
            "source_r2_key": (
                f"{p_mke}1c219087_4-1-25-Spring-Election---Cast-Vote-Record-1-of-4.xlsx"
            ),
            "bundle_key": "wi_mke",
        },
        {
            "source_r2_key": (
                f"{p_mke}08b87d74_4-1-25-Spring-Election---Cast-Vote-Record---4-of-4.xlsx"
            ),
            "bundle_key": "wi_mke",
        },
        {
            "source_r2_key": (
                f"{p_vdb}ca/pre2024__san_diego__CVR_Export_20220329143949CG49.csv.gz"
            ),
            "bundle_key": "ca_sd",
        },
        {
            "source_r2_key": (
                f"{p_vdb}ca/pre2024__san_diego__CVR_Export_20220329145305CG50.csv.gz"
            ),
            "bundle_key": "ca_sd",
        },
        {"source_r2_key": f"{p_vdb}wi/Sauk__feb2020cvrreport_1_.xlsx", "bundle_key": "wi_sauk"},
        {"source_r2_key": f"{p_vdb}wi/Sauk__apr2020cvrreport_1_.xlsx", "bundle_key": "wi_sauk"},
        {"source_r2_key": f"{p_vdb}wi/Sauk__aug2020cvrreport_1_.xlsx", "bundle_key": "wi_sauk"},
        {"source_r2_key": f"{p_pueblo}pueblo_2022g_cvr_redacted.xlsx", "bundle_key": "co_pueblo"},
        {
            "source_r2_key": f"{p_pueblo}pueblo_2022g_recount_cvr_redacted.xlsx",
            "bundle_key": "co_pueblo",
        },
    ]
    decisions = select_canonical_cvr_keys(entries)
    assert all(d.keep for d in decisions), [d for d in decisions if not d.keep]


def test_trust_fail_closed_mirror_tokens_group_and_unrecognized_values() -> None:
    for key in (
        "raw/tx/bexar_mirror.csv",
        "raw/tx/mirror/bexar_2024.csv",
        "raw/tx/mirror_bexar_2024.csv",
        "raw/tx/bexar-mirror-2024.csv",
    ):
        assert infer_source_trust(key) == "unverified_third_party_mirror", key
        assert (
            infer_source_trust(key, existing_trust="official_or_primary")
            == "unverified_third_party_mirror"
        ), key

    assert (
        infer_source_trust("raw/tx/bexar_2024.csv", source_group="third_party_mirror")
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust(
            "raw/tx/bexar_2024.csv",
            existing_trust="unknown_tier",
        )
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv"
        )
        == "official_or_primary"
    )
    assert enforce_trust_reconciliation("", True) is False
    assert enforce_trust_reconciliation("unknown_tier", True) is False
    assert enforce_trust_reconciliation("academic_or_research", True) is True


def test_cross_state_special_jurisdictions_do_not_hijack() -> None:
    res_mpls_ks = resolve_silver_geo(
        "raw/ks/minneapolis_2024_general.csv",
        state_abbr="KS",
    )
    assert res_mpls_ks.state_abbr == "KS"
    assert res_mpls_ks.geo_code == "STATE:KS"

    res_sf_tx = resolve_silver_geo(
        "raw/tx/city_of_santa_fe_2024.csv",
        state_abbr="TX",
    )
    assert res_sf_tx.state_abbr == "TX"
    assert res_sf_tx.geo_code == "STATE:TX"

    res_chi_in = resolve_silver_geo(
        "raw/in/new_chicago_2024.csv",
        state_abbr="IN",
    )
    assert res_chi_in.state_abbr == "IN"
    assert res_chi_in.geo_code == "STATE:IN"


def test_partial_cvr_coverage_is_series_scoped_and_ignores_department_token() -> None:
    entries = [
        {"source_r2_key": "raw/tx/harris_2024_part1.zip", "bundle_key": "tx"},
        {"source_r2_key": "raw/tx/harris_2024_part2.zip", "bundle_key": "tx"},
        {"source_r2_key": "raw/oh/franklin_2024_part2.zip", "bundle_key": "oh"},
        {"source_r2_key": "raw/tx/cvr_part1.zip", "bundle_key": "tx"},
        {"source_r2_key": "raw/oh/cvr_part2.zip", "bundle_key": "oh"},
        {"source_r2_key": "raw/tx/department2_cvr.csv", "bundle_key": "tx"},
    ]
    decisions = {d.source_r2_key: d for d in select_canonical_cvr_keys(entries)}

    assert decisions["raw/tx/harris_2024_part2.zip"].partial_cvr_coverage is False
    assert decisions["raw/oh/franklin_2024_part2.zip"].partial_cvr_coverage is True
    assert decisions["raw/oh/franklin_2024_part2.zip"].partial_reason == "missing_first_shard"
    assert decisions["raw/oh/cvr_part2.zip"].partial_cvr_coverage is True
    assert decisions["raw/oh/cvr_part2.zip"].partial_reason == "missing_first_shard"
    assert decisions["raw/tx/department2_cvr.csv"].partial_cvr_coverage is False
    assert is_partial_cvr_coverage(
        "raw/tx/department2_cvr.csv",
        extra_keys=["raw/tx/harris_2024_part2.zip"],
    ) == (False, "")


def test_oracle_quarantine_gates_and_override_superseded_skip() -> None:
    pii_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/vt/Hubbardton_File_4.zip"
    ocr_key = "raw/fetched-tier-bc/tier4_serp_ma/cvr/ma_pelham_cvr.pdf"
    enc_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
        "san_diego__Vote_Cast_2022_GP_San_Diego.zip"
    )
    opaque_key = (
        "raw/fetched-tier-bc/tier18_greedy_2026_terr/ar_tally_enr/"
        "ar_20260106_232c8b44_2026_january_special_election_FullDataFile.json.gz"
    )
    deschutes_bad = "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__deschutes__cvr.csv.gz"
    deschutes_good = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/"
        "pre2024__deschutes__OR_Deschutes_2020_Nov_General_Official_Election.cvr.csv.gz"
    )

    entries = [
        {"source_r2_key": pii_key, "bundle_key": "vt", "row_count": 10},
        {"source_r2_key": ocr_key, "bundle_key": "ma", "row_count": 10},
        {"source_r2_key": enc_key, "bundle_key": "ca", "row_count": 10},
        {"source_r2_key": opaque_key, "bundle_key": "ar", "row_count": 10},
        {
            "source_r2_key": deschutes_bad,
            "bundle_key": "or",
            "row_count": 500,
            "total_votes": 20000,
        },
        {
            "source_r2_key": deschutes_good,
            "bundle_key": "or",
            "row_count": 500,
            "total_votes": 20000,
        },
    ]
    decisions = {d.source_r2_key: d for d in select_canonical_cvr_keys(entries)}

    for hard_key, expected_prefix in (
        (pii_key, "oracle_manual_review_gate:"),
        (ocr_key, "oracle_manual_review_gate:"),
        (enc_key, "oracle_encrypted_archive"),
        (opaque_key, "oracle_opaque_uuid_enr"),
    ):
        dec = decisions[hard_key]
        assert dec.keep is False, hard_key
        assert dec.stage == "oracle_quarantine", hard_key
        assert dec.exclusion_reason.startswith(expected_prefix), dec.exclusion_reason
        assert dec.canonical_keeper_key == "", hard_key

    d_bad = decisions[deschutes_bad]
    d_good = decisions[deschutes_good]
    assert d_bad.keep is False
    assert d_bad.stage == "oracle_quarantine"
    assert d_bad.exclusion_reason == "known_mirror_duplicate"
    assert d_bad.canonical_keeper_key == d_good.source_r2_key
    assert d_good.keep is True


def test_review_round2_backslash_mirror_boundaries_shards_and_non_linking() -> None:
    from r2_silver_intake.intake.overrides import IntakeOverride

    # Finding #1: backslash paths still hit fail-closed PII gate and overrides.
    bs_pii = r"raw\fetched-tier-bc\votedatabase_cvr_mirror\vt\Hubbardton_File_4.zip"
    bs_dec = select_canonical_cvr_keys([{"source_r2_key": bs_pii, "bundle_key": "vt"}])[0]
    assert bs_dec.keep is False
    assert bs_dec.stage == "oracle_quarantine"
    assert bs_dec.exclusion_reason.startswith("oracle_manual_review_gate:")
    assert bs_dec.canonical_keeper_key == ""

    # Finding #2: mirror/mirrors segment + group boundaries vs exact safe containers.
    assert (
        infer_source_trust(
            "raw/round1_open_mirrors/tx_bexar_2024.csv",
            source_group="third_party_mirror",
        )
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust("raw/github_2026/tx_bexar_mirror.csv") == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust("raw/third_party/mirror/minneapolis_official_cvr_scrape.csv")
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust("raw/tx/county_mirrors/bexar_2024.csv")
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust("raw/tx/bexar_2024.csv", source_group="third_party_mirrors")
        == "unverified_third_party_mirror"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv",
            source_group="tier18_greedy_dataverse_mirrors",
        )
        == "official_or_primary"
    )
    assert (
        infer_source_trust(
            "raw/fetched-tier-bc/tier18_greedy_dataverse_mirrors/round1_open_mirrors/"
            "minneapolis_official_cvr/2025/2025-Mayor-Cast-Vote-Record.csv",
            source_group="third_party_mirror",
        )
        == "unverified_third_party_mirror"
    )

    # Finding #3: CamelCase PartN, leaf-start part_N, hyphenated part-N survive dedup.
    shard_entries = [
        {"source_r2_key": "raw/tx/tx_harris_2024_CVRPart1.csv", "bundle_key": "b1"},
        {"source_r2_key": "raw/tx/tx_harris_2024_CVRPart2.csv", "bundle_key": "b2"},
        {
            "source_r2_key": "raw/tx/harris/part_1_2024.csv",
            "bundle_key": "b1",
            "jurisdiction_name": "Harris",
            "state_abbr": "TX",
        },
        {
            "source_r2_key": "raw/tx/harris/part_2_2024.csv",
            "bundle_key": "b2",
            "jurisdiction_name": "Harris",
            "state_abbr": "TX",
        },
        {"source_r2_key": "raw/tx/harris-part-2.csv", "bundle_key": "b2"},
        {"source_r2_key": "raw/tx/DEPARTMENT2_CVR.CSV", "bundle_key": "b2"},
    ]
    shard_decs = {d.source_r2_key: d for d in select_canonical_cvr_keys(shard_entries)}
    assert shard_decs["raw/tx/tx_harris_2024_CVRPart2.csv"].keep is True
    assert shard_decs["raw/tx/harris/part_2_2024.csv"].keep is True
    assert shard_decs["raw/tx/harris-part-2.csv"].partial_cvr_coverage is True
    assert shard_decs["raw/tx/DEPARTMENT2_CVR.CSV"].partial_cvr_coverage is False
    assert is_partial_cvr_coverage(
        "raw/tx/part_2_cvr.csv",
        extra_keys=["raw/tx/part_3_cvr.csv"],
    ) == (True, "missing_first_shard")

    # Finding #4: non-state prefixes (in_person_*) must not hallucinate IN.
    assert resolve_silver_geo("raw/cvr/in_person_chicago_2024.csv").geo_code == "CITY:1714000"
    assert resolve_silver_geo("raw/cvr/in_person_san_francisco_2024.csv").geo_code == "06075"
    assert (
        resolve_silver_geo(
            "raw/cvr/in_person_2024.csv",
            jurisdiction_name="City of Chicago",
        ).geo_code
        == "CITY:1714000"
    )

    # Finding #5 & #6: overrides-only superseded_skip, Sheboygan dup linkage, and non-linking
    # on state_fallback / empty geo_code.
    or_old = "raw/fetched-tier-bc/local_browser_harvest/or_socrata/or_8h6y_5uec.csv"
    or_unrelated = "raw/fetched-tier-bc/tier29e_final_pickups/or/unrelated_unknown.csv"
    or_decs = {
        d.source_r2_key: d
        for d in select_canonical_cvr_keys(
            [
                {"source_r2_key": or_old, "bundle_key": "b1"},
                {"source_r2_key": or_unrelated, "bundle_key": "b2"},
            ]
        )
    }
    assert or_decs[or_old].keep is False
    assert or_decs[or_old].exclusion_reason == "override_superseded_skip"
    assert or_decs[or_old].canonical_keeper_key == ""

    custom_ov = (
        IntakeOverride(
            match_r2_key="mystery_old.csv",
            format="superseded_skip",
            reason="planted superseded control",
        ),
    )
    myst_decs = {
        d.source_r2_key: d
        for d in select_canonical_cvr_keys(
            [
                {"source_r2_key": "mystery_old.csv", "bundle_key": "b1"},
                {"source_r2_key": "totally_unrelated_mystery.csv", "bundle_key": "b2"},
            ],
            overrides=custom_ov,
        )
    }
    assert myst_decs["mystery_old.csv"].keep is False
    assert myst_decs["mystery_old.csv"].exclusion_reason == "override_superseded_skip"
    assert myst_decs["mystery_old.csv"].canonical_keeper_key == ""

    sheb_dup = "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/Sheboygan__cvr.csv.gz"
    sheb_keep = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/wi/"
        "Sheboygan__SheboyganNovemberGeneral2020202009150914bdf.cvr.csv.gz"
    )
    sheb_decs = {
        d.source_r2_key: d
        for d in select_canonical_cvr_keys(
            [
                {"source_r2_key": sheb_dup, "bundle_key": "wi"},
                {"source_r2_key": sheb_keep, "bundle_key": "wi"},
            ]
        )
    }
    assert sheb_decs[sheb_dup].keep is False
    assert sheb_decs[sheb_dup].exclusion_reason == "known_mirror_duplicate"
    assert sheb_decs[sheb_dup].canonical_keeper_key == sheb_keep
    assert sheb_decs[sheb_keep].keep is True

    # Non-dedup deferred-parser gates in KNOWN_MISLABELED_MIRROR_KEYS must not link to sibling CVRs.
    la_vsap = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__la.csv.gz"
    la_real = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__los_angeles__real_cvr.csv.gz"
    la_decs = {
        d.source_r2_key: d
        for d in select_canonical_cvr_keys(
            [
                {"source_r2_key": la_vsap, "bundle_key": "ca"},
                {"source_r2_key": la_real, "bundle_key": "ca"},
            ]
        )
    }
    assert la_decs[la_vsap].keep is False
    assert la_decs[la_vsap].stage == "oracle_quarantine"
    assert la_decs[la_vsap].exclusion_reason == "oracle_quarantine:quarantine_defer_vsap_parser"
    assert la_decs[la_vsap].canonical_keeper_key == ""
    assert la_decs[la_real].keep is True

    # Finding #7: Dallas unscoped folder, chunked .part001 stem, and direct single-key parity.
    assert is_partial_cvr_coverage(
        "raw/fetched-tier-bc/h1_promoted/tx_dallas_2024_general.csv.gz",
        extra_keys=["raw/other/tx_dallas_2024_primary_part1.csv.gz"],
    ) == (True, "dallas_tx_2024g_missing_part1")
    assert is_partial_cvr_coverage(
        "raw/tx/harris_2024_part2.csv.gz.part001",
        extra_keys=["raw/tx/harris_2024_part1.csv.gz"],
    ) == (False, "")
    assert is_partial_cvr_coverage("raw/oh/franklin_2024_part2.zip") == (
        True,
        "missing_first_shard",
    )
