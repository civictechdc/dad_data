"""Planted negative controls for heterogeneous Silver ODCS, sqlite EViD, and 7 curated builders."""

from __future__ import annotations

from pathlib import Path

from ddk.odcs_sql_runner import compile_contract_quality_counters
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli.silver_gold_curated_schemas import (
    coerce_precinct_id,
    is_non_contest_office,
    is_subtotal_label,
    parse_clean_votes,
)
from r2_silver_intake.cli.silver_gold_curated_topics import (
    build_ces_state_year,
    build_fl_evid_hourly_checkins,
    build_ga_rla_audit_summary,
    build_geojson_precinct_coverage,
    build_openelections_county_summary,
    build_state_precinct_turnout_excel,
    build_tx_2024_vtd_county_summary,
)
from r2_silver_intake.cli.silver_gold_rollup_io import select_catalog_artifacts
from r2_silver_intake.intake.silver_odcs_curated import (
    CURATED_SILVER_TARGETS,
    HETEROGENEOUS_SILVER_FAMILIES,
    load_curated_silver_contracts,
    run_curated_silver_odcs_gate,
    validate_heterogeneous_silver_families,
)
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    run_silver_odcs_quality_gate,
)


def _write_pq(path: Path, data: dict[str, list[object]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(data), path)
    return path


def test_sqlite_evid_contract_compiles_with_zero_unmapped_rules() -> None:
    contracts = load_curated_silver_contracts(CONTRACTS_DIR)
    assert "silver_sqlite_evid.odcs.json" in contracts
    for target in CURATED_SILVER_TARGETS:
        compiled = compile_contract_quality_counters(
            contracts[target.contract_filename],
            table_name=target.table_name,
            dialect="duckdb",
        )
        assert compiled["unmapped"] == []
        assert len(compiled["rules"]) >= 3


def test_heterogeneous_tabular_validates_per_file_without_unify_schemas_crash(
    tmp_path: Path,
) -> None:
    """Incompatible schemas across sibling tabular/excel/tar_bundle files MUST pass per-file."""
    silver = tmp_path / "silver" / "v1"
    # File 1 has `votes` as int64 + extra col A; File 2 has `votes` as string + extra col B.
    # Calling pa.unify_schemas() across them would crash with ArrowTypeError!
    _write_pq(
        silver / "tabular" / "table_a.parquet",
        {
            "source_r2_key": ["raw/tx/a.csv"],
            "source_sha256": ["a" * 64],
            "county": ["Travis"],
            "votes": [100],
        },
    )
    _write_pq(
        silver / "tabular" / "table_b.parquet",
        {
            "source_r2_key": ["raw/ga/b.csv"],
            "source_sha256": ["b" * 64],
            "district": ["CD-01"],
            "votes": ["250"],
        },
    )
    _write_pq(
        silver / "excel" / "sheet_a.parquet",
        {
            "source_r2_key": ["raw/co/turnout.xlsx"],
            "source_sha256": ["c" * 64],
            "precinct": [4215601243.0],
            "ballots_cast": ["500"],
        },
    )
    _write_pq(
        silver / "tar_bundle" / "oe_a.parquet",
        {
            "source_bundle_key": ["raw/oe/bundle.tar.gz"],
            "source_r2_key": ["raw/oe/bundle.tar.gz"],
            "office": ["U.S. House"],
            "votes": ["42"],
        },
    )
    rep = validate_heterogeneous_silver_families(silver, families=HETEROGENEOUS_SILVER_FAMILIES)
    assert rep["verdict"] == "PASS", rep["failures"]
    assert rep["files_checked"] == 4
    assert rep["files_passed"] == 4
    assert rep["files_failed"] == 0


def test_heterogeneous_planted_pii_case_collision_and_missing_provenance_fail_closed(
    tmp_path: Path,
) -> None:
    silver = tmp_path / "silver" / "v1"
    # 1. Planted voter PII column (ssn / birth_date / voter_id)
    _write_pq(
        silver / "tabular" / "leaked_pii.parquet",
        {
            "source_r2_key": ["raw/xx/leaked.csv"],
            "source_sha256": ["1" * 64],
            "voter_id": ["V12345"],
            "ssn": ["123-45-6789"],
            "birth_date": ["1980-01-01"],
        },
    )
    # 2. Planted case-colliding columns within one file
    _write_pq(
        silver / "excel" / "case_clash.parquet",
        {
            "source_r2_key": ["raw/xx/clash.xlsx"],
            "source_sha256": ["2" * 64],
            "Votes": [10],
            "votes": [20],
        },
    )
    # 3. Planted null provenance value
    _write_pq(
        silver / "tar_bundle" / "null_prov.parquet",
        {
            "source_r2_key": [None],
            "source_sha256": ["3" * 64],
            "office": ["Governor"],
        },
    )
    rep = validate_heterogeneous_silver_families(silver)
    assert rep["verdict"] == "FAIL"
    assert rep["files_failed"] == 3
    check_ids = {f["check_id"] for f in rep["failures"]}
    assert "hetero:zero-pii-columns" in check_ids
    assert "hetero:no-case-collision" in check_ids
    assert "hetero:non-null-source_r2_key" in check_ids


def test_sqlite_evid_odcs_gate_passes_clean_and_rejects_negative_checkins(tmp_path: Path) -> None:
    silver = tmp_path / "silver" / "v1"
    clean_path = _write_pq(
        silver / "tabular" / "chunk_fl_evid_checkins_agg.parquet",
        {
            "source_r2_key": ["raw/fl/evid-db.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["Library"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [25],
        },
    )
    _write_pq(
        silver / "tabular" / "sqlite_other_table.parquet",
        {
            "source_r2_key": ["raw/other/db.sqlite3"],
            "source_sha256": ["b" * 64],
            "county": ["Dane"],
            "ballots": [100],
        },
    )
    ok = run_curated_silver_odcs_gate(silver, engine="duckdb-python", require_sqlite_evid=True)
    assert ok["verdict"] == "PASS", ok["failures"]
    assert ok["sqlite_evid"]["verdict"] == "PASS"
    assert ok["sqlite_evid"]["passed_rule_count"] >= 3
    assert "tabular/sqlite_other_table.parquet" in ok["sqlite_evid"]["envelope_files"]

    # Plant negative checkin_count -> fail closed.
    _write_pq(
        clean_path,
        {
            "source_r2_key": ["raw/fl/evid-db.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["Library"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [-5],
        },
    )
    bad = run_curated_silver_odcs_gate(silver, engine="duckdb-python", require_sqlite_evid=True)
    assert bad["verdict"] == "FAIL"
    assert any(f["check_id"] == "sqlite-evid-checkin-count-non-negative" for f in bad["failures"])


def test_select_catalog_artifacts_curated_allowlist_preserves_3_family_default() -> None:
    catalog = {
        "release_ordinal": 3,
        "families": {
            "cvr_canonical": {"artifacts": []},
            "enr": {"artifacts": []},
            "pdf_reports": {"artifacts": []},
            "geojson": {
                "artifacts": [
                    {
                        "silver_r2_key": "silver/v1/geojson/ar_sbec_2024.parquet",
                        "raw_r2_keys": ["raw/ar/sites.geojson"],
                    }
                ]
            },
            "tabular": {
                "artifacts": [
                    {
                        "silver_r2_key": "silver/v1/tabular/chunk_fl_evid_checkins_agg.parquet",
                        "raw_r2_keys": ["raw/fl/evid.sqlite3"],
                    },
                    {
                        "silver_r2_key": "silver/v1/tabular/unrelated_huge_table.parquet",
                        "raw_r2_keys": ["raw/other/huge.csv"],
                    },
                ]
            },
        },
        "pre_normalized_parquets": {
            "entries": [
                {"r2_key": "companions-cache/eavs_big_harvests/ces_state_year.parquet"},
                {"r2_key": "companions-cache/eavs_big_harvests/unrelated.parquet"},
            ]
        },
    }
    default_sel = select_catalog_artifacts(catalog, {"entries": {}})
    assert set(default_sel.keys()) == {"cvr_canonical", "enr", "pdf_reports"}

    curated_sel = select_catalog_artifacts(
        catalog,
        {"entries": {}},
        curated_allowlist={
            "geojson": ("*.parquet",),
            "tabular": ("chunk_fl_evid_*.parquet",),
            "pre_normalized_parquets": ("*ces_state_year.parquet",),
        },
    )
    assert [a["silver_r2_key"] for a in curated_sel["geojson"]] == [
        "silver/v1/geojson/ar_sbec_2024.parquet"
    ]
    assert [a["silver_r2_key"] for a in curated_sel["tabular"]] == [
        "silver/v1/tabular/chunk_fl_evid_checkins_agg.parquet"
    ]
    assert [a["silver_r2_key"] for a in curated_sel["pre_normalized_parquets"]] == [
        "companions-cache/eavs_big_harvests/ces_state_year.parquet"
    ]

    # Private enclave key inside curated family MUST fail closed.
    bad_cat = dict(catalog)
    bad_cat["families"] = dict(catalog["families"])
    bad_cat["families"]["geojson"] = {
        "artifacts": [{"silver_r2_key": "silver_private/v1/geojson/secret.parquet"}]
    }
    with pytest.raises(ValueError, match="private-enclave"):
        select_catalog_artifacts(bad_cat, {"entries": {}}, curated_allowlist={"geojson": ("*",)})


def test_openelections_planted_readme_and_registered_voters_stripped(tmp_path: Path) -> None:
    jc_pq = _write_pq(
        tmp_path / "tier21d_open_mirrors_jcervas_2026_de__4cf160482e01.parquet",
        {
            "state": ["DE", "DE", "DE", "DE", "DE"],
            "county": ["New Castle", "New Castle", "New Castle", "New Castle", "Kent"],
            "office": ["US House", "US House", "Registered Voters", "US House", "US House"],
            "party": ["DEM", "REP", "", "DEM", "DEM"],
            "votes": ["1000", "NA", "999999", "500000", "400"],
            "source_name": ["", "", "", "README metadata row!", ""],
            "join_rule_to_crosswalk": ["", "", "", "precinct -> p26", ""],
            "source_member": [
                "Elections/2026/US-House/DE_2026_house_precinct.csv",
                "Elections/2026/US-House/DE_2026_house_precinct.csv",
                "Elections/2026/US-House/DE_2026_house_precinct.csv",
                "Elections/2026-precinct-sources/sources.csv",
                "Elections/2026/US-House/DE_2026_house_precinct_bymode.csv",
            ],
            "source_r2_key": ["raw/jcervas_2026_delta.tar.gz"] * 5,
        },
    )
    out = tmp_path / "silver_openelections_county_summary.parquet"
    meta = build_openelections_county_summary([jc_pq], out)
    assert meta["row_count"] == 1
    rows = pq.read_table(out).to_pylist()
    assert rows[0]["State_Abbr"] == "DE"
    assert rows[0]["county_name"] == "NEW CASTLE"
    assert rows[0]["office_canonical"] == "US_HOUSE"
    assert rows[0]["party_canonical"] == "DEM"
    # Neither 999999 (Registered Voters), 500000 (README metadata), nor 400 (bymode) leaked!
    assert rows[0]["total_votes"] == 1000

    # Negative votes must fail closed!
    with pytest.raises(ValueError, match="Negative vote count"):
        parse_clean_votes("-42")
    assert parse_clean_votes("NA") is None
    assert is_non_contest_office("Registered Voters") is True


def test_excel_planted_subtotals_double_precincts_and_3x_wi_dedup(tmp_path: Path) -> None:
    assert coerce_precinct_id(4215601243.0) == "4215601243"
    assert is_subtotal_label("Countywide") is True
    assert is_subtotal_label("Electionwide") is True
    assert is_subtotal_label("County Totals:") is True

    # 1. CO with double precincts and planted Total/footer rows
    co_pq = _write_pq(
        tmp_path / "tier1_co__b05a59ce430e.parquet",
        {
            "county": ["Adams", "Adams", "Total", "End of worksheet"],
            "precinct": [4215601243.0, 4215601244.0, None, None],
            "active_voters": ["100", "200", "300", ""],
            "inactive_voters": ["10", "20", "30", ""],
            "total_voters": ["110", "220", "330", ""],
            "ballots_cast": ["90", "180", "270", ""],
            "total_voter_turnout": ["81.8", "81.8", "81.8", ""],
            "source_sheet": ["2024GEPrecinctVoterTurnout"] * 4,
            "source_r2_key": ["raw/tier1_co/2024GeneralPrecinctVoterTurnout.xlsx"] * 4,
            "source_sha256": ["a" * 64] * 4,
        },
    )
    # 2. El Dorado CA with Countywide / Electionwide subtotals + repeated sections
    ca_pq = _write_pq(
        tmp_path / "tier29e_final_pickups__1187d335ff48.parquet",
        {
            "precinct": [
                "Countywide",
                "Electionwide",
                "102-02",
                "Mail",
                "Election Day",
                "102-02",
                "Mail",
                "Election Day",
            ],
            "registered_voters": [None, None, None, "1000", "1000", None, "1000", "1000"],
            "voters_cast": [None, None, None, "700", "100", None, "700", "100"],
            "source_sheet": ["Sheet1"] * 8,
            "source_r2_key": ["raw/ca/eldorado_2024g_sovc_prec.xlsx"] * 8,
            "source_sha256": ["b" * 64] * 8,
        },
    )
    # 3. Three identical copies of WI 2026G ward workbook sharing the same content SHA-256
    wi_sha = "5bb79fab6b71ee985fe420991943ba1fd92f6c2a453770d12b16ea0ca38f88a0"
    wi_payload = {
        "page_sheet": ["Sheet2", "Sheet2", "Sheet2"],
        "contest_name": ["Gov"] * 3,
        "precinct_or_unit": ["GOVERNOR"] * 3,
        "choice_or_metric": [
            "ADAMS Town of ADAMS Wards 1-3 | col_2",
            "Town of BIG FLATS Wards 1-2 | col_2",
            "County Totals: | col_2",
        ],
        "raw_value": ["600", "400", "1000"],
        "row_type": ["contest_choice"] * 3,
        "source_sha256": [wi_sha] * 3,
    }
    wi1 = _write_pq(
        tmp_path / "tier26a_cloud_unicorns__6793698a9e41.parquet",
        {**wi_payload, "source_r2_key": ["raw/wi/wi_2026_11_general_ward_by_ward.xlsx"] * 3},
    )
    wi2 = _write_pq(
        tmp_path / "tier12_chrome_beta_wi__0f4f89e1d448.parquet",
        {**wi_payload, "source_r2_key": ["raw/wi/wi_2026g_ward_by_ward.xlsx"] * 3},
    )
    wi3 = _write_pq(
        tmp_path / "w3_nvra_terr__7592d97dae99.parquet",
        {**wi_payload, "source_r2_key": ["raw/wi_dup/wi_2026g_ward_by_ward.xlsx"] * 3},
    )

    out = tmp_path / "silver_state_precinct_turnout_excel.parquet"
    build_state_precinct_turnout_excel([co_pq, ca_pq, wi1, wi2, wi3], out)
    by_state = {r["State_Abbr"]: r for r in pq.read_table(out).to_pylist()}
    assert set(by_state.keys()) == {"CO", "CA", "WI"}
    assert by_state["CO"]["ballots_cast"] == 270
    assert by_state["CO"]["n_precincts_or_wards"] == 2
    assert by_state["CA"]["registered_voters"] == 1000
    assert by_state["CA"]["ballots_cast"] == 800
    # WI MUST be 1,000 (not 3,000 from 3x dup and not 2,000 from County Totals subtotal!)
    assert by_state["WI"]["ballots_cast"] == 1000
    assert by_state["WI"]["deduplicated_duplicate_files"] == 2


def test_tx_vtd_and_geojson_and_ces_and_ga_rla_and_fl_evid_offline_builders(tmp_path: Path) -> None:
    # TX VTD separates geo vs non-geo/early/mail and ignores historical members
    tx_pq = _write_pq(
        tmp_path / "tx_vtd.parquet",
        {
            "fips": ["201", "201", "201", "201"],
            "vtd": ["0001", "EV_MAIL", "0001", "0002"],
            "vtdkeyvalue": ["100", "", "100", "101"],
            "office": ["President", "President", "President", "President"],
            "party": ["D", "D", "D", "R"],
            "name": ["Cand D", "Cand D", "Cand D", "Cand R"],
            "votes": ["500", "250", "999999", "NA"],
            "_source_member": [
                "2024_General_Election_Returns.csv",
                "2024_General_Election_Returns.csv",
                "2020_General_Election_Returns.csv",
                "2024_General_Election_Returns.csv",
            ],
        },
    )
    tx_out = tmp_path / "silver_tx_2024_vtd_county_summary.parquet"
    build_tx_2024_vtd_county_summary(tx_pq, tx_out)
    tx_rows = pq.read_table(tx_out).to_pylist()
    assert len(tx_rows) == 1
    assert tx_rows[0]["county_fips_2022"] == "48201"
    assert tx_rows[0]["geo_vtd_votes"] == 500
    assert tx_rows[0]["non_geo_early_mail_votes"] == 250
    assert tx_rows[0]["total_votes"] == 750

    # GeoJSON projection pushdown works even with huge geometry_json & properties_json
    geo_pq = _write_pq(
        tmp_path / "geo.parquet",
        {
            "source_r2_key": ["raw/dra2020_vtd_2020_v08/NC/Geojson_NC.v08.zip"] * 2,
            "source_sha256": ["a" * 64] * 2,
            "feature_index": [0, 1],
            "feature_id": ["f0", "f1"],
            "geometry_type": ["Polygon", "Polygon"],
            "lon_min": [-80.0, -79.0],
            "lat_min": [35.0, 35.5],
            "lon_max": [-79.5, -78.5],
            "lat_max": [35.5, 36.0],
            "centroid_lon": [-79.75, -78.75],
            "centroid_lat": [35.25, 35.75],
            "coords_valid": [True, True],
            "properties_json": ["{}" * 100] * 2,
            "geometry_json": ["X" * 1000] * 2,
        },
    )
    geo_out = tmp_path / "silver_geojson_precinct_coverage.parquet"
    build_geojson_precinct_coverage([("silver/v1/geojson/nc.parquet", geo_pq)], geo_out)
    geo_rows = pq.read_table(geo_out).to_pylist()
    assert geo_rows[0]["state_abbr"] == "NC"
    assert geo_rows[0]["cohort"] == "dra2020_vtd"
    assert geo_rows[0]["feature_count"] == 2
    assert geo_rows[0]["centroid_lon_mean"] == -79.25

    # CES rejects out-of-[0, 1] share
    ces_bad = _write_pq(
        tmp_path / "ces_bad.parquet",
        {
            "Year": [2024],
            "State_Abbr": ["VA"],
            "county_fips_coverage_share": [1.25],
            "unweighted_n": [100],
            "weighted_n": [100.0],
            "effective_n": [90.0],
            "vv_turnout_valid_n": [100],
            "vv_turnout_rate": [0.7],
            "vv_turnout_matched_rate": [0.7],
            "vv_file_match_share": [0.8],
            "vv_reg_active_share": [0.8],
            "self_turnout_valid_n": [100],
            "self_turnout_rate": [0.75],
            "mode_valid_n": [100],
            "mode_in_person_ed_share": [0.5],
            "mode_early_in_person_share": [0.3],
            "mode_mail_absentee_share": [0.2],
            "pid3_dem_share": [0.4],
            "pid3_rep_share": [0.4],
            "pid3_ind_share": [0.2],
            "race_white_share": [0.6],
            "race_black_share": [0.2],
            "race_hispanic_share": [0.1],
            "race_asian_share": [0.05],
            "race_other_share": [0.05],
            "gender_female_share": [0.52],
            "educ_ba_plus_share": [0.4],
            "mean_age": [45.0],
        },
    )
    with pytest.raises(ValueError, match=r"out of \[0, 1\]"):
        build_ces_state_year(ces_bad, tmp_path / "silver_ces_state_year.parquet")

    # GA RLA separates BC from candidate rows and keeps statewide county_fips_2022 NULL
    ga_pq = _write_pq(
        tmp_path / "ga.parquet",
        {
            "Year": [2026, 2026, 2026],
            "State_Abbr": ["GA", "GA", "GA"],
            "county_fips_2022": ["13001", "13001", None],
            "county_name": ["Appling", "Appling", "Statewide"],
            "report_scope": ["county", "county", "statewide"],
            "contest_id": ["1", "1", "1"],
            "contest_name": ["US Senate", "US Senate", "US Senate"],
            "detail_id": ["BC", "1:NP", "1:NP"],
            "detail_name": ["Ballots Cast", "Cand A", "Cand A"],
            "original_count": [1000, 600, 100000],
            "audit_count": [1000, 602, 100005],
            "difference": [0, 2, 5],
            "source_zip": ["ga.zip"] * 3,
        },
    )
    ga_out = tmp_path / "silver_ga_rla_audit_summary.parquet"
    build_ga_rla_audit_summary(ga_pq, ga_out)
    ga_rows = {r["geo_code"]: r for r in pq.read_table(ga_out).to_pylist()}
    assert ga_rows["13001"]["sum_original"] == 600
    assert ga_rows["13001"]["ballots_cast_original"] == 1000
    assert ga_rows["STATE:GA"]["county_fips_2022"] is None
    assert ga_rows["STATE:GA"]["net_diff"] == 5

    # FL EViD enforces k >= 11 primary + complementary suppression across county-day hours
    ev5 = _write_pq(
        tmp_path / "evid_5m.parquet",
        {
            "county_fips_2022": ["12001"] * 3,
            "state_abbr": ["FL"] * 3,
            "county_code": ["ALA"] * 3,
            "county_name": ["Alachua County"] * 3,
            "election_year": [2016] * 3,
            "voting_date": ["2016-10-24"] * 3,
            "polling_location": ["Lib"] * 3,
            "bucket_5min_local": ["07:55", "08:00", "09:00"],
            "bucket_hour_local": [7, 8, 9],
            "after_7pm_flag": [False, False, False],
            "total_checkins": [5, 50, 120],
            "after_7pm_checkins": [0, 0, 0],
            "white_checkins_k11": [None, 30, 80],
            "black_checkins_k11": [None, 20, 40],
            "hispanic_checkins_k11": [None, 0, 0],
            "asian_other_unknown_checkins_k11": [None, 0, 0],
            "demographic_suppressed_flag": [True, False, False],
        },
    )
    evsq = _write_pq(
        tmp_path / "evid_sq.parquet",
        {
            "source_r2_key": ["raw/fl/evid.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["Lib"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [175],
        },
    )
    ev_out = tmp_path / "silver_fl_evid_hourly_checkins.parquet"
    build_fl_evid_hourly_checkins(ev5, evsq, ev_out)
    ev_by_hr = {r["bucket_hour_local"]: r for r in pq.read_table(ev_out).to_pylist()}
    # Hour 7 (5 < 11) -> primary suppressed; Hour 8 (50, next smallest) -> complementary suppressed!
    assert ev_by_hr[7]["k_suppressed"] is True and ev_by_hr[7]["total_checkins"] is None
    assert ev_by_hr[7]["n_5min_buckets"] is None
    assert ev_by_hr[8]["k_suppressed"] is True and ev_by_hr[8]["total_checkins"] is None
    assert ev_by_hr[8]["n_5min_buckets"] is None
    assert ev_by_hr[9]["k_suppressed"] is False and ev_by_hr[9]["total_checkins"] == 120
    assert ev_by_hr[9]["n_5min_buckets"] == 1
    assert "sqlite_county_year_diff" not in pq.read_schema(ev_out).names


def test_p0_1_openelections_leaf_dedup_underscore_counties_and_jcervas_overlap(
    tmp_path: Path,
) -> None:
    """P0-1 planted controls: cross-bundle leaf dedup, underscore/LaSalle, jcervas US_HOUSE."""
    # Bundle A & Bundle B carry the same TX county CSV under different directory prefixes.
    oe_a = _write_pq(
        tmp_path / "openelections_2025_2026_delta__a841e878b890.parquet",
        {
            "county": ["LaSalle", "Jim_Hogg", "La Salle"],
            "office": ["Governor", "U.S. Representative", "U.S. Representative"],
            "party": ["REP", "DEM", "REP"],
            "votes": ["1000", "400", "700"],
            "source_member": ["tx/2026/20261103__tx__general__county.csv"] * 3,
            "source_r2_key": ["raw/openelections_2025_2026_top_level_delta.tar.gz"] * 3,
        },
    )
    oe_b = _write_pq(
        tmp_path / "openelections_dec24_delta_tx_2026__dd8933dad35c.parquet",
        {
            "county": ["LaSalle", "Jim_Hogg", "La Salle"],
            "office": ["Governor", "U.S. Representative", "U.S. Representative"],
            "party": ["REP", "DEM", "REP"],
            "votes": ["1000", "400", "700"],
            "source_member": ["2026/20261103__tx__general__county.csv"] * 3,
            "source_r2_key": ["raw/openelections_2026_12_24/oe_tx_2026_dec24.tar.gz"] * 3,
        },
    )
    # UT bundle with Box_Elder underscore county & both county + precinct CSVs (precinct must drop!)
    oe_ut = _write_pq(
        tmp_path / "openelections_dec24_delta_ut_2026__0a883b7cc6a0.parquet",
        {
            "county": ["Box_Elder", "Box Elder"],
            "office": ["U.S. House", "U.S. House"],
            "party": ["REP", "REP"],
            "votes": ["500", "500"],
            "source_member": [
                "2026/20261103__ut__general__county.csv",
                "2026/20261103__ut__general__box_elder__precinct.csv",
            ],
            "source_r2_key": ["raw/openelections_2026_12_24/oe_ut_2026_dec23.tar.gz"] * 2,
        },
    )
    # jcervas overlapping TX/UT US_HOUSE (must be suppressed!) + non-overlapping KY (must stay!)
    jc = _write_pq(
        tmp_path / "tier17_github_tally_ncs3_jcervas_202__b031b44897b2.parquet",
        {
            "state": ["TX", "UT", "KY"],
            "county": ["Jim Hogg", "Box Elder", "Fayette"],
            "office": ["US House", "US House", "US House"],
            "party": ["DEM", "REP", "DEM"],
            "votes": ["400", "500", "9000"],
            "source_member": [
                "TX_2026_house_precinct.csv",
                "UT_2026_house_precinct.csv",
                "KY_2026_house_precinct.csv",
            ],
            "source_r2_key": ["raw/tier17_github_tally_ncs3/jcervas_2026_37states/jc.tar.gz"] * 3,
        },
    )
    out = tmp_path / "silver_openelections_county_summary.parquet"
    build_openelections_county_summary([oe_a, oe_b, oe_ut, jc], out)
    rows = pq.read_table(out).to_pylist()
    by_key = {(r["State_Abbr"], r["county_name"], r["office_canonical"]): r for r in rows}

    # Every row classified as civic_or_academic_reference (never official_or_primary!)
    assert {r["source_trust"] for r in rows} == {"civic_or_academic_reference"}
    # Leaf dedup prevents 2x inflation on TX Governor; LaSalle -> LA SALLE!
    assert by_key[("TX", "LA SALLE", "GOVERNOR")]["total_votes"] == 1000
    assert by_key[("TX", "LA SALLE", "US_HOUSE")]["total_votes"] == 700
    # Jim_Hogg -> JIM HOGG and jcervas overlapping TX US_HOUSE suppressed (1x = 400, not 800)!
    assert by_key[("TX", "JIM HOGG", "US_HOUSE")]["total_votes"] == 400
    # Box_Elder -> BOX ELDER, precinct CSV suppressed by county CSV, and jcervas suppressed (500)!
    assert by_key[("UT", "BOX ELDER", "US_HOUSE")]["total_votes"] == 500
    # Non-overlapping jcervas KY US_HOUSE preserved cleanly!
    assert by_key[("KY", "FAYETTE", "US_HOUSE")]["total_votes"] == 9000


def test_p1_1_fl_evid_county_year_complementary_and_gate_hardening(tmp_path: Path) -> None:
    """P1-1 planted negative controls: 1-hour-day county-year suppression + hardened validator."""
    from r2_silver_intake.cli.silver_gold_curated_schemas import (
        FL_EVID_HOURLY_CHECKINS_SCHEMA,
        validate_curated_topic_parquet,
    )

    # County-year with a 1-hour day (5 check-ins, primary suppressed) + a 2nd day with 3 hours.
    # County-year Pass 2 MUST suppress a second hour (and a third on that multi-hour day) so neither
    # county-year nor any multi-hour county-day has n_sup == 1!
    ev5 = _write_pq(
        tmp_path / "evid_1hr.parquet",
        {
            "county_fips_2022": ["12001"] * 4,
            "state_abbr": ["FL"] * 4,
            "county_code": ["ALA"] * 4,
            "county_name": ["Alachua County"] * 4,
            "election_year": [2016] * 4,
            "voting_date": ["2016-10-24", "2016-10-25", "2016-10-25", "2016-10-25"],
            "polling_location": ["Lib"] * 4,
            "bucket_5min_local": ["07:55", "08:00", "09:00", "19:05"],
            "bucket_hour_local": [7, 8, 9, 19],
            "after_7pm_flag": [False, False, False, True],
            "total_checkins": [5, 30, 80, 100],
            "after_7pm_checkins": [0, 0, 0, 4],  # 4 in [1, 10] MUST be masked to NULL!
            "white_checkins_k11": [None, 20, 50, 60],
            "black_checkins_k11": [None, 10, 30, 40],
            "hispanic_checkins_k11": [None, 0, 0, 0],
            "asian_other_unknown_checkins_k11": [None, 0, 0, 0],
            "demographic_suppressed_flag": [True, False, False, False],
        },
    )
    evsq = _write_pq(
        tmp_path / "evid_sq.parquet",
        {
            "source_r2_key": ["raw/fl/evid.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["Lib"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [215],
        },
    )
    ev_out = tmp_path / "silver_fl_evid_hourly_checkins.parquet"
    build_fl_evid_hourly_checkins(ev5, evsq, ev_out)
    rows = pq.read_table(ev_out).to_pylist()
    assert sum(1 for r in rows if r["k_suppressed"]) >= 2
    by_dh = {(r["voting_date"], r["bucket_hour_local"]): r for r in rows}
    assert by_dh[("2016-10-24", 7)]["k_suppressed"] is True
    assert by_dh[("2016-10-24", 7)]["n_5min_buckets"] is None
    # Hour 19 had after_7pm_checkins=4 (in [1, 10]); suppress whole row (no partial null).
    assert by_dh[("2016-10-25", 19)]["k_suppressed"] is True
    assert by_dh[("2016-10-25", 19)]["total_checkins"] is None
    assert by_dh[("2016-10-25", 19)]["after_7pm_checkins"] is None
    assert by_dh[("2016-10-25", 19)]["n_5min_buckets"] is None
    assert by_dh[("2016-10-25", 9)]["k_suppressed"] is False
    assert by_dh[("2016-10-25", 9)]["total_checkins"] == 80
    assert by_dh[("2016-10-25", 9)]["after_7pm_checkins"] == 0

    # Validator negative controls: after_7pm_checkins=4, non-null n_5min_buckets, n_sup=1.
    bad_rows = [dict(r) for r in rows]
    bad_rows[2]["after_7pm_checkins"] = 4
    bad_pq = tmp_path / "bad_a7.parquet"
    pq.write_table(pa.Table.from_pylist(bad_rows, schema=FL_EVID_HOURLY_CHECKINS_SCHEMA), bad_pq)
    with pytest.raises(ValueError, match="after_7pm_checkins"):
        validate_curated_topic_parquet("silver_fl_evid_hourly_checkins", bad_pq)

    bad_n5m = [dict(r) for r in rows]
    bad_n5m[0]["n_5min_buckets"] = 5
    bad_n5m_pq = tmp_path / "bad_n5m.parquet"
    pq.write_table(pa.Table.from_pylist(bad_n5m, schema=FL_EVID_HOURLY_CHECKINS_SCHEMA), bad_n5m_pq)
    with pytest.raises(ValueError, match="n_5min_buckets"):
        validate_curated_topic_parquet("silver_fl_evid_hourly_checkins", bad_n5m_pq)

    bad_nsup = [dict(r) for r in rows]
    for r in bad_nsup[1:]:
        r["k_suppressed"] = False
        r["suppression_kind"] = "none"
        r["n_5min_buckets"] = 1
        r["total_checkins"] = 50
        r["after_7pm_checkins"] = 0
    bad_nsup_pq = tmp_path / "bad_nsup.parquet"
    pq.write_table(
        pa.Table.from_pylist(bad_nsup, schema=FL_EVID_HOURLY_CHECKINS_SCHEMA), bad_nsup_pq
    )
    with pytest.raises(ValueError, match="n_sup=1"):
        validate_curated_topic_parquet("silver_fl_evid_hourly_checkins", bad_nsup_pq)


def test_v510_fl_evid_hourly_single_race_pigeonhole_and_joint_gate(tmp_path: Path) -> None:
    """V5-10-B2: block 100% single-race, null pigeonhole n_5min_buckets, pass joint k11 gate."""
    from r2_silver_intake.cli.sanitize_fl_evid_5min import sanitize_fl_evid_5min
    from r2_silver_intake.k11_wide_gate import check_wide_k11_disclosure

    ev5 = _write_pq(
        tmp_path / "evid_v510.parquet",
        {
            "county_fips_2022": ["12001"] * 4,
            "state_abbr": ["FL"] * 4,
            "county_code": ["ALA"] * 4,
            "county_name": ["Alachua County"] * 4,
            "election_year": [2016] * 4,
            "voting_date": ["2016-10-24"] * 4,
            "polling_location": ["A", "B", "A", "B"],
            "bucket_5min_local": ["08:00", "08:00", "09:00", "09:00"],
            "bucket_hour_local": [8, 8, 9, 9],
            "after_7pm_flag": [False, False, False, False],
            # Hour 8: pigeonhole 6 + 6 = 12 with n_5m=2 (12 - 1 == 11 <= 11) -> n_5min_buckets=None!
            # Hour 9: 100% single-race (24, 0, 0, 0) -> demographic_suppressed=True!
            "total_checkins": [6, 6, 12, 12],
            "after_7pm_checkins": [0, 0, 0, 0],
            "white_checkins_k11": [None, None, 12, 12],
            "black_checkins_k11": [None, None, 0, 0],
            "hispanic_checkins_k11": [None, None, 0, 0],
            "asian_other_unknown_checkins_k11": [None, None, 0, 0],
            "demographic_suppressed_flag": [True, True, False, False],
        },
    )
    evsq = _write_pq(
        tmp_path / "evid_sq_v510.parquet",
        {
            "source_r2_key": ["raw/fl/evid.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["A"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [36],
        },
    )
    ev_hr = tmp_path / "silver_fl_evid_hourly_checkins.parquet"
    build_fl_evid_hourly_checkins(ev5, evsq, ev_hr)
    by_hr = {r["bucket_hour_local"]: r for r in pq.read_table(ev_hr).to_pylist()}
    assert by_hr[8]["k_suppressed"] is False
    assert by_hr[8]["total_checkins"] == 12
    assert by_hr[8]["n_5min_buckets"] is None
    assert by_hr[9]["k_suppressed"] is False
    assert by_hr[9]["demographic_suppressed"] is True
    assert by_hr[9]["white_checkins_k11"] is None
    assert by_hr[9]["n_5min_buckets"] == 2

    san5 = tmp_path / "san5.parquet"
    receipt = sanitize_fl_evid_5min(ev5, san5, hourly_parquet=ev_hr)
    assert receipt["gate_passed"] is True
    assert receipt["output_rows"] == 2
    assert receipt["output_demo_unsuppressed_rows"] == 0
    with pq.ParquetFile(san5) as pf, pq.ParquetFile(ev_hr) as hpf:
        assert check_wide_k11_disclosure(pf, hourly_pf=hpf, require_wide_columns=True) == (
            True,
            "",
            "",
        )

    # Bonus: Pass 2 county-year exact-pin (day1=5 + day2=7 -> rem=12, n_sup=2) suppresses day3=20.
    ev_cy = _write_pq(
        tmp_path / "evid_cy_pin.parquet",
        {
            "county_fips_2022": ["12001"] * 4,
            "state_abbr": ["FL"] * 4,
            "county_code": ["ALA"] * 4,
            "county_name": ["Alachua County"] * 4,
            "election_year": [2016] * 4,
            "voting_date": ["2016-10-24", "2016-10-25", "2016-10-26", "2016-10-27"],
            "polling_location": ["A"] * 4,
            "bucket_5min_local": ["08:00"] * 4,
            "bucket_hour_local": [8, 8, 8, 8],
            "after_7pm_flag": [False] * 4,
            "total_checkins": [5, 7, 20, 40],
            "after_7pm_checkins": [0] * 4,
            "white_checkins_k11": [None] * 4,
            "black_checkins_k11": [None] * 4,
            "hispanic_checkins_k11": [None] * 4,
            "asian_other_unknown_checkins_k11": [None] * 4,
            "demographic_suppressed_flag": [True] * 4,
        },
    )
    evsq_cy = _write_pq(
        tmp_path / "evid_sq_cy.parquet",
        {
            "source_r2_key": ["raw/fl/evid.sqlite3"],
            "source_sha256": ["a" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["A"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [72],
        },
    )
    ev_cy_out = tmp_path / "silver_fl_evid_hourly_cy.parquet"
    build_fl_evid_hourly_checkins(ev_cy, evsq_cy, ev_cy_out)
    cy_by_date = {r["voting_date"]: r for r in pq.read_table(ev_cy_out).to_pylist()}
    assert cy_by_date["2016-10-24"]["k_suppressed"] is True
    assert cy_by_date["2016-10-25"]["k_suppressed"] is True
    assert cy_by_date["2016-10-26"]["k_suppressed"] is True
    assert cy_by_date["2016-10-27"]["k_suppressed"] is False


def test_p2_exact_duplicate_columns_and_heterogeneous_failed_rule_count(tmp_path: Path) -> None:
    """P2-1 & P2-2: exact duplicate columns fail closed AND gate failed_rule_count counts them."""
    silver = tmp_path / "silver" / "v1"
    _write_pq(
        silver / "geojson" / "g.parquet",
        {
            "source_r2_key": ["raw/nc/p.geojson"],
            "source_sha256": ["a" * 64],
            "feature_index": [0],
            "feature_id": ["f0"],
            "geometry_type": ["Point"],
            "lon_min": [-78.6],
            "lat_min": [35.7],
            "lon_max": [-78.6],
            "lat_max": [35.7],
            "centroid_lon": [-78.6],
            "centroid_lat": [35.7],
            "coords_valid": [True],
            "properties_json": ["{}"],
            "geometry_json": ['{"type":"Point","coordinates":[-78.6,35.7]}'],
        },
    )
    # Write a tabular Parquet with exact duplicate column names ["votes", "votes"]!
    dup_tbl = pa.table(
        [pa.array(["raw/dup.csv"]), pa.array([10]), pa.array([20])],
        names=["source_r2_key", "votes", "votes"],
    )
    dup_path = silver / "tabular" / "dup_cols.parquet"
    dup_path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(dup_tbl, dup_path)

    res = validate_heterogeneous_silver_families(silver, families=("tabular",))
    assert res["verdict"] == "FAIL"
    assert any(f["check_id"] == "hetero:no-case-collision" for f in res["failures"])

    receipt = run_silver_odcs_quality_gate(
        silver, engine="duckdb-python", families=["geojson"], include_curated=True
    )
    assert receipt["verdict"] == "FAIL"
    assert receipt["failed_rule_count"] >= 1


def test_silver_odcs_gate_include_curated_wiring(tmp_path: Path) -> None:
    """Verify thin --include-curated delegation inside run_silver_odcs_quality_gate."""
    silver = tmp_path / "silver" / "v1"
    _write_pq(
        silver / "geojson" / "g.parquet",
        {
            "source_r2_key": ["raw/nc/p.geojson"],
            "source_sha256": ["a" * 64],
            "feature_index": [0],
            "feature_id": ["f0"],
            "geometry_type": ["Point"],
            "lon_min": [-78.6],
            "lat_min": [35.7],
            "lon_max": [-78.6],
            "lat_max": [35.7],
            "centroid_lon": [-78.6],
            "centroid_lat": [35.7],
            "coords_valid": [True],
            "properties_json": ["{}"],
            "geometry_json": ['{"type":"Point","coordinates":[-78.6,35.7]}'],
        },
    )
    _write_pq(
        silver / "tabular" / "chunk_fl_evid_checkins_agg.parquet",
        {
            "source_r2_key": ["raw/fl/evid.sqlite3"],
            "source_sha256": ["b" * 64],
            "source_table": ["evid"],
            "county": ["ALA"],
            "location_or_precinct": ["Lib"],
            "election_label": ["2016"],
            "time_bucket_5min": ["2000-01-01 08:00:00"],
            "status_label": [""],
            "checkin_count": [30],
        },
    )
    receipt = run_silver_odcs_quality_gate(
        silver, engine="duckdb-python", families=["geojson"], include_curated=True
    )
    assert receipt["verdict"] == "PASS", receipt["failures"]
    assert receipt["curated"]["sqlite_evid"]["verdict"] == "PASS"
    assert receipt["curated"]["heterogeneous"]["families"]["tabular"]["files_passed"] == 1
