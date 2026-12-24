"""Comprehensive unit + planted-negative-control tests for Wave 4C JSON/GIS/ENR & PII policy."""

from __future__ import annotations

import gzip
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any

import pandas as pd
import pytest

from r2_silver_intake.cli import assert_no_private_leaks
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_json_and_rescues import (
    run_phase_a_json_structured,
    run_phase_b_pii_rescues,
)
from r2_silver_intake.common import assert_entity_grain_pii_clean
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_COLUMNS,
    reconcile_vote_type_totals,
)
from r2_silver_intake.intake.adapters.geojson import GEOJSON_FEATURES_COLUMNS
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    is_control_metadata_json,
    parse_esri_json_to_geojson_df,
    parse_structured_json_table,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.pii_policy import classify_pii_columns, sanitize_dataframe_for_silver


def _lonlat_to_web_mercator(lon: float, lat: float) -> tuple[float, float]:
    earth_r = 6_378_137.0
    x = math.radians(lon) * earth_r
    y = earth_r * math.log(math.tan((math.pi / 4.0) + (math.radians(lat) / 2.0)))
    return (x, y)


class _FakeR2Client:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.download_calls: list[str] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.uploaded_jsons: dict[str, Any] = {}

    def download_to_file(self, key: str, dest_path: Path) -> None:
        self.download_calls.append(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.blobs[key])

    def put_file(self, key: str, src_path: Path, *, content_type: str = "") -> tuple[str, str, int]:
        _ = content_type
        raw = src_path.read_bytes()
        self.uploaded_files[key] = raw
        return "a" * 64, "b" * 32, len(raw)

    def put_json(self, key: str, payload: Any) -> bytes:
        self.uploaded_jsons[key] = payload
        return json.dumps(payload).encode("utf-8")


# ---------------------------------------------------------------------------
# 1. Tally / Clarity / VT ENR JSON adapter tests
# ---------------------------------------------------------------------------


def test_parse_tally_enr_json_mo_fulldatafile_and_conservation() -> None:
    mo_payload = {
        "ElectionData": {
            "ElectionName": "2024 Missouri General Election",
            "ElectionDate": "2024-11-05",
            "StateName": "Missouri",
        },
        "TurnoutData": {
            "PrecinctsParticipating": 3100,
            "PrecinctsReported": 3100,
        },
        "ContestData": [
            {
                "ContestId": "101",
                "ContestName": "United States Senator",
                "ContestType": "Federal",
                "VoteFor": 1,
                "Choices": [
                    {
                        "ChoiceId": "1",
                        "ChoiceName": "Candidate Alpha",
                        "Party": "REP",
                        "TotalVotes": 1650000,
                        "VoteTypes": [
                            {"Name": "Election Day", "Votes": 1100000},
                            {"Name": "Absentee", "Votes": 350000},
                            {"Name": "Early Voting", "Votes": 200000},
                        ],
                    },
                    {
                        "ChoiceId": "2",
                        "ChoiceName": "Candidate Beta (DEM)",
                        "TotalVotes": 1250000,
                        "VoteTypes": [
                            {"Name": "Election Day", "Votes": 700000},
                            {"Name": "Absentee", "Votes": 400000},
                            {"Name": "Early Voting", "Votes": 150000},
                        ],
                    },
                ],
            }
        ],
    }
    raw = json.dumps(mo_payload).encode("utf-8")
    assert classify_json_payload(raw, r2_key="raw/mo/FullDataFile.json") == "tally_enr"

    df = parse_tally_enr_json(
        raw,
        source_r2_key="raw/mo/FullDataFile.json",
        source_sha256="1" * 64,
        state_abbr="MO",
    )
    assert list(df.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert len(df) == 6
    assert set(df["vendor"]) == {"tally_enr_json"}
    assert set(df["vote_type"]) == {"Election Day", "Absentee", "Early Voting"}
    assert int(df["votes"].sum()) == 2_900_000
    assert df.loc[df["choice_id"] == "2", "party"].iloc[0] == "DEM"
    assert df.loc[df["choice_id"] == "2", "choice_name"].iloc[0] == "Candidate Beta"
    assert reconcile_vote_type_totals(df) == []


def test_parse_clarity_summary_and_vt_enr_json() -> None:
    clarity_wrapped = {
        "ver": "387428",
        "sum": [
            {
                "CATKEY": "C_1",
                "CAT": "Federal",
                "C": "United States Senator",
                "K": "1000",
                "VF": 1,
                "TP": 99,
                "PR": 96,
                "CH": ["Alice Example", "Bob Example"],
                "P": ["DEM", "REP"],
                "V": [510000, 490000],
            }
        ],
        "settings": {
            "sequoiaelectiondetails": {
                "electionname": "2026 Iowa General",
                "electiondate": "2026-11-03",
                "clientname": "State of Iowa",
            }
        },
    }
    raw_clarity = json.dumps(clarity_wrapped).encode("utf-8")
    assert classify_json_payload(raw_clarity, r2_key="raw/ia/summary.json") == "tally_enr"
    df_c = parse_tally_enr_json(
        raw_clarity, source_r2_key="raw/ia/summary.json", source_sha256="2" * 64, state_abbr="IA"
    )
    assert len(df_c) == 2
    assert int(df_c["votes"].sum()) == 1_000_000
    assert df_c["jurisdiction_name"].iloc[0] == "State of Iowa"
    assert reconcile_vote_type_totals(df_c) == []

    vt_payload = {
        "ElectionResults": {
            "ElectionName": "2024 Vermont General Election",
            "ElectionDate": "2024-11-05",
            "Contests": [
                {
                    "ContestId": "vt-gov",
                    "ContestName": "Governor",
                    "VoteFor": 1,
                    "Counties": [
                        {
                            "CountyName": "Chittenden",
                            "Candidates": [
                                {
                                    "CandidateId": "1",
                                    "CandidateName": "Pat Green",
                                    "Party": "REP",
                                    "Votes": 42000,
                                },
                                {
                                    "CandidateId": "2",
                                    "CandidateName": "Sam Blue",
                                    "Party": "DEM",
                                    "Votes": 38000,
                                },
                            ],
                        }
                    ],
                }
            ],
        }
    }
    df_vt = parse_tally_enr_json(
        json.dumps(vt_payload).encode("utf-8"),
        source_r2_key="raw/vt/ElectionResults.json",
        source_sha256="3" * 64,
        state_abbr="VT",
    )
    assert len(df_vt) == 2
    assert df_vt["jurisdiction_name"].iloc[0] == "Chittenden"
    assert int(df_vt["votes"].sum()) == 80_000
    assert reconcile_vote_type_totals(df_vt) == []

    # Zero-vote pre-election stub returns empty; negative votes raise ValueError.
    zero_stub = {"ContestData": [{"ContestName": "Gov", "Choices": [{"Name": "A", "Votes": 0}]}]}
    assert parse_tally_enr_json(json.dumps(zero_stub).encode(), source_r2_key="raw/stub.json").empty
    neg_stub = {"ContestData": [{"ContestName": "Gov", "Choices": [{"Name": "A", "Votes": -5}]}]}
    with pytest.raises(ValueError, match="Negative vote"):
        parse_tally_enr_json(json.dumps(neg_stub).encode(), source_r2_key="raw/neg.json")


# ---------------------------------------------------------------------------
# 2. Esri GIS JSON (Web Mercator 3857 -> WGS84) & GeoJSON tests
# ---------------------------------------------------------------------------


def test_parse_esri_json_web_mercator_3857_to_wgs84() -> None:
    pts_wgs84 = [
        (-121.35, 44.02),
        (-121.25, 44.02),
        (-121.25, 44.10),
        (-121.35, 44.10),
        (-121.35, 44.02),
    ]
    ring_3857 = [list(_lonlat_to_web_mercator(lon, lat)) for lon, lat in pts_wgs84]
    esri_payload = {
        "spatialReference": {"wkid": 102100, "latestWkid": 3857},
        "features": [
            {
                "attributes": {
                    "OBJECTID": 17,
                    "PRECINCT": "DESCHUTES-01",
                    "created_user": "gis_admin",
                },
                "geometry": {"rings": [ring_3857]},
            }
        ],
    }
    raw_gz = gzip.compress(json.dumps(esri_payload).encode("utf-8"))
    assert (
        classify_json_payload(raw_gz, r2_key="raw/or/or_deschutes_precincts.esri.json.gz")
        == "esri_gis"
    )

    df = parse_esri_json_to_geojson_df(
        raw_gz,
        source_r2_key="raw/or/or_deschutes_precincts.esri.json.gz",
        source_sha256="4" * 64,
        drop_cols=["created_user"],
    )
    assert list(df.columns) == list(GEOJSON_FEATURES_COLUMNS)
    assert len(df) == 1
    assert bool(df.loc[0, "coords_valid"]) is True
    assert df.loc[0, "geometry_type"] == "Polygon"
    assert df.loc[0, "feature_id"] == "17"
    assert math.isclose(float(df.loc[0, "lon_min"]), -121.35, abs_tol=1e-5)
    assert math.isclose(float(df.loc[0, "lon_max"]), -121.25, abs_tol=1e-5)
    assert math.isclose(float(df.loc[0, "lat_min"]), 44.02, abs_tol=1e-5)
    assert math.isclose(float(df.loc[0, "lat_max"]), 44.10, abs_tol=1e-5)
    props = json.loads(str(df.loc[0, "properties_json"]))
    assert props == {"OBJECTID": 17, "PRECINCT": "DESCHUTES-01"}
    assert "created_user" not in props


def test_parse_bare_esri_list_and_geojson_gz_and_socrata_geom() -> None:
    # Bare list Esri JSON (e.g., ky_sbe_precincts_gis.json)
    ky_bare = [
        {
            "attributes": {"OBJECTID": 1, "PrecinctName": "White Oak"},
            "geometry": {
                "rings": [[[-85.13, 37.13], [-85.12, 37.13], [-85.12, 37.12], [-85.13, 37.13]]]
            },
        }
    ]
    df_ky = parse_esri_json_to_geojson_df(
        json.dumps(ky_bare).encode(), source_r2_key="raw/ky/ky_sbe_precincts_gis.json"
    )
    assert len(df_ky) == 1
    assert bool(df_ky.loc[0, "coords_valid"]) is True

    # Socrata the_geom
    socrata_geo = [
        {
            "ward_precinct": "01001",
            "the_geom": {"type": "Point", "coordinates": [-87.6298, 41.8781]},
        }
    ]
    raw_soc = json.dumps(socrata_geo).encode()
    assert classify_json_payload(raw_soc, r2_key="raw/il/chicago_precincts.json") == "esri_gis"
    df_soc = parse_esri_json_to_geojson_df(raw_soc, source_r2_key="raw/il/chicago_precincts.json")
    assert len(df_soc) == 1
    assert df_soc.loc[0, "geometry_type"] == "Point"
    assert bool(df_soc.loc[0, "coords_valid"]) is True


# ---------------------------------------------------------------------------
# 3. Structured tabular JSON/JSONL & control-metadata skipping tests
# ---------------------------------------------------------------------------


def test_structured_json_tables_census_bea_hud_jsonl_and_control_skip() -> None:
    # Control metadata skipped cleanly
    for ctrl in (
        "raw/finance/ca_sco.odcs.json",
        "raw/w7/w7a_receipt.json",
        "raw/w3/Manifest.json",
        "raw/w3/manifest.json",
        "raw/api/_fetch_state.json",
        "raw/api/_dataset_list.json",
        "raw/docs/api_schemas/census.json",
        "raw/enr/last-updated.json",
        "raw/big/archive.parts.json",
        "raw/big/parts.json",
    ):
        assert is_control_metadata_json(ctrl) is True, ctrl
    assert is_control_metadata_json("raw/census/cps_voting_disability.json") is False
    assert is_control_metadata_json("raw/mo/FullDataFile.json") is False

    # Census array-of-arrays
    census_raw = json.dumps(
        [
            ["NAME", "B01001_001E", "state"],
            ["Alabama", "5024279", "01"],
            ["Alaska", "733391", "02"],
        ]
    ).encode("utf-8")
    df_cen = parse_structured_json_table(
        census_raw,
        source_r2_key="raw/census/census_s1810.json",
        source_sha256="a" * 64,
        source_group="w2_equity_api",
    )
    assert len(df_cen) == 2
    assert list(df_cen["name"]) == ["Alabama", "Alaska"]
    assert df_cen["_source_group"].iloc[0] == "w2_equity_api"

    # BEA API JSON
    bea_raw = json.dumps(
        {
            "BEAAPI": {
                "Results": {
                    "Data": [
                        {"GeoFips": "01001", "TimePeriod": "2024", "DataValue": "12345"},
                        {"GeoFips": "01003", "TimePeriod": "2024", "DataValue": "67890"},
                    ]
                }
            }
        }
    ).encode("utf-8")
    df_bea = parse_structured_json_table(
        bea_raw, source_r2_key="raw/bea/regional_gdp.json", source_sha256="b" * 64
    )
    assert len(df_bea) == 2
    assert set(df_bea["geo_fips"]) == {"01001", "01003"}

    # HUD USPS crosswalk JSON
    hud_raw = json.dumps(
        {
            "data": {
                "year": "2024",
                "quarter": "3",
                "results": [
                    {"zip": "20001", "geoid": "11001", "res_ratio": 1.0, "meta": {"a": 1}},
                ],
            }
        }
    ).encode("utf-8")
    df_hud = parse_structured_json_table(
        hud_raw, source_r2_key="raw/hud/zip_county_2024q3.json", source_sha256="c" * 64
    )
    assert len(df_hud) == 1
    assert df_hud["zip"].iloc[0] == "20001"
    assert json.loads(df_hud["meta"].iloc[0]) == {"a": 1}

    # JSONL .jsonl.gz with drop_cols scrubbing top-level and nested user_ip
    jsonl_bytes = gzip.compress(
        (
            json.dumps(
                {
                    "leaid": "0100005",
                    "lea_name": "Albertville",
                    "user_ip": "1.2.3.4",
                    "hdr": {"user_ip": "1.2.3.4", "ok": True},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "leaid": "0100006",
                    "lea_name": "Marshall",
                    "user_ip": "5.6.7.8",
                    "hdr": {"ok": True},
                }
            )
            + "\n"
        ).encode("utf-8")
    )
    df_jl = parse_structured_json_table(
        jsonl_bytes,
        source_r2_key="raw/urban/urban_ccd_directory.jsonl.gz",
        source_sha256="d" * 64,
        drop_cols=["user_ip"],
    )
    assert len(df_jl) == 2
    assert "user_ip" not in df_jl.columns
    assert "1.2.3.4" not in df_jl["hdr"].iloc[0]


# ---------------------------------------------------------------------------
# 4. Audited PII Policy: Positive Controls (Rescued) & Negative Controls (Blocked)
# ---------------------------------------------------------------------------


def test_pii_policy_positive_controls_rescued() -> None:
    # 1. VRL bill database: GENERAL_VoterID is a state statute flag, NOT voter PII.
    pol_vrl = classify_pii_columns(
        ["uuid", "state", "GENERAL_VoterID", "voter_id"],
        r2_key="raw/policy/jloffredo/vrl_bill_database.csv",
        license_class="open_academic_civic",
        source_group="jloffredo_laws",
    )
    assert pol_vrl["admissible"] is True
    assert pol_vrl["real_pii_cols"] == []
    assert "GENERAL_VoterID" in pol_vrl["benign_cols"]

    # 2. OH Franklin precinct splits GeoJSON: ArcGIS created_user / last_edited_user -> drop_cols.
    pol_oh = classify_pii_columns(
        [
            "PRECINCT",
            "created_user",
            "last_edited_user",
            "creator",
            "editor",
            "modifiedby",
            "hasemail",
        ],
        r2_key="raw/gis/oh_franklin_precinct_splits.geojson.gz",
        license_class="public_domain_county",
        source_group="oh_gis",
    )
    assert pol_oh["admissible"] is True
    assert pol_oh["real_pii_cols"] == []
    assert set(pol_oh["drop_cols"]) == {
        "created_user",
        "last_edited_user",
        "creator",
        "editor",
        "modifiedby",
        "hasemail",
    }

    # 3. AZ Maricopa voting precincts GeoJSON: DistrictFullName is precinct/district name.
    pol_az = classify_pii_columns(
        ["PCTNUM", "DistrictFullName", "full_name"],
        r2_key="raw/gis/az_maricopa_voting_precincts.geojson",
        license_class="public_domain_county",
    )
    assert pol_az["admissible"] is True
    assert pol_az["real_pii_cols"] == []
    assert "DistrictFullName" in pol_az["benign_cols"]
    assert "full_name" in pol_az["benign_cols"]

    # 4. ND VIP 2024 General: County Auditor Phone is public election office contact.
    pol_nd = classify_pii_columns(
        ["County", "County Auditor Phone", "clerk_phone", "pocemail", "pocname", "pocphone"],
        r2_key="raw/vip/nd_vip_2024_general.csv",
        license_class="public_domain_state",
        source_group="nd_vip",
    )
    assert pol_nd["admissible"] is True
    assert pol_nd["real_pii_cols"] == []
    assert "County Auditor Phone" in pol_nd["benign_cols"]

    # 5. Verified Voting Verifier: user_ip stripped via drop_cols.
    pol_vv = classify_pii_columns(
        ["state", "county", "equipment_type", "user_ip"],
        r2_key="raw/verified_voting/verified_voting_verifier_2026.json",
        license_class="open_academic_civic",
        source_group="verified_voting",
    )
    assert pol_vv["admissible"] is True
    assert pol_vv["real_pii_cols"] == []
    assert pol_vv["drop_cols"] == ["user_ip"]

    # 6. WY candidates public ballot table: First/Last Name, Campaign Telephone, Email Address.
    pol_wy = classify_pii_columns(
        ["Office", "First Name", "Last Name", "Campaign Telephone", "Email Address"],
        r2_key="raw/state_admin/wy_candidates_2026.csv",
        license_class="public_domain_state",
        source_group="wy_candidates",
    )
    assert pol_wy["admissible"] is True
    assert pol_wy["real_pii_cols"] == []

    # Verify sanitize_dataframe_for_silver yields a DataFrame passing strict Silver PII guard.
    df_vrl = pd.DataFrame({"uuid": ["1"], "state": ["NC"], "GENERAL_VoterID": ["1"]})
    clean_vrl, renames = sanitize_dataframe_for_silver(
        df_vrl, pol_vrl, entity_grain="voter_aggregate"
    )
    assert "GENERAL_VoterID" in renames
    assert_entity_grain_pii_clean(clean_vrl, entity_grain="voter_aggregate")


def test_pii_policy_planted_negative_controls_always_blocked() -> None:
    # 1. Provisional voter file
    p1 = classify_pii_columns(
        ["county", "full_name", "res_addr_street", "phone_num"],
        r2_key="raw/nc/provisional_20241105.txt",
        license_class="public_domain_state",
    )
    assert p1["admissible"] is False
    assert p1["real_pii_cols"]

    # 2. NC Registration Repair voter file
    p2 = classify_pii_columns(
        ["County", "Full Name", "NCID #"],
        r2_key="raw/nc/RegistrationRepair.csv",
        license_class="public_domain_state",
    )
    assert p2["admissible"] is False
    assert "NCID #" in p2["real_pii_cols"]

    # 3. NY Socrata campaign contributions / filers
    p3 = classify_pii_columns(
        ["flng_ent_first_name", "flng_ent_last_name", "org_amt"],
        r2_key="raw/ny/ny_socrata_contributions_2024.json",
        license_class="public_domain_state",
    )
    assert p3["admissible"] is False
    assert "flng_ent_first_name" in p3["real_pii_cols"]

    # 4. Private browser / terms restricted license ALWAYS blocked even with benign columns!
    p4 = classify_pii_columns(
        ["county", "votes", "DistrictFullName"],
        r2_key="raw/gis/az_maricopa_voting_precincts.geojson",
        license_class="private_browser_or_terms_restricted",
    )
    assert p4["admissible"] is False
    assert "private_browser_or_terms_restricted" in p4["reason"]

    # 5. Unknown file with real PII identifiers MUST fail closed
    for col in (
        "ssn",
        "social_security",
        "dob",
        "date_of_birth",
        "birth_year",
        "drivers_license",
        "dl_num",
        "vuid",
        "voter_reg_num",
        "res_addr",
        "residential_address",
        "home_address",
        "treasurer_first_name",
        "voter_id",
        "email",
        "phone",
    ):
        pol = classify_pii_columns(
            ["county", col],
            r2_key="raw/misc/unknown_dataset.csv",
            license_class="open_academic_civic",
        )
        assert pol["admissible"] is False, f"Expected fail-closed block for column {col!r}"
        assert col in pol["real_pii_cols"]

    # 6. Unknown non-candidate table with first_name + last_name MUST fail closed
    p6 = classify_pii_columns(
        ["county", "first_name", "last_name"],
        r2_key="raw/misc/mystery_people.csv",
        license_class="open_academic_civic",
    )
    assert p6["admissible"] is False


# ---------------------------------------------------------------------------
# 5. End-to-End Offline CLI Pipeline + Audit Gate + Resume + --help smoke check
# ---------------------------------------------------------------------------


def test_wave4c_phase_a_and_b_end_to_end_and_audit_pass(tmp_path: Path) -> None:
    mo_tally = json.dumps(
        {
            "ElectionData": {"ElectionName": "2024 MO General", "ElectionDate": "2024-11-05"},
            "ContestData": [
                {
                    "ContestId": "1",
                    "ContestName": "Governor",
                    "Choices": [
                        {
                            "ChoiceId": "1",
                            "ChoiceName": "Jane Doe (DEM)",
                            "TotalVotes": 100,
                            "VoteTypes": [
                                {"Name": "Election Day", "Votes": 60},
                                {"Name": "Absentee", "Votes": 40},
                            ],
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")

    ring_3857 = [
        list(_lonlat_to_web_mercator(lon, lat))
        for lon, lat in ((-121.35, 44.02), (-121.25, 44.02), (-121.25, 44.10), (-121.35, 44.02))
    ]
    esri_gz = gzip.compress(
        json.dumps(
            {
                "spatialReference": {"wkid": 3857},
                "features": [
                    {
                        "attributes": {"OBJECTID": 1, "NAME": "Deschutes 1", "created_user": "adm"},
                        "geometry": {"rings": [ring_3857]},
                    }
                ],
            }
        ).encode("utf-8")
    )
    census_json = json.dumps([["NAME", "B01001_001E"], ["Alabama", "5024279"]]).encode("utf-8")
    hidden_pii_json = json.dumps([{"county": "Wake", "ssn": "123-45-6789"}]).encode("utf-8")

    # Phase B files (rescued + planted blocks)
    vrl_csv = b"uuid,state,GENERAL_VoterID\nu1,NC,1\nTotal,,1\n"
    oh_geo_gz = gzip.compress(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "f1",
                        "geometry": {"type": "Point", "coordinates": [-83.0, 39.96]},
                        "properties": {
                            "PRECINCT": "COLUMBUS-1A",
                            "created_user": "arcgis_svc",
                            "last_edited_user": "arcgis_svc",
                        },
                    }
                ],
            }
        ).encode("utf-8")
    )
    nd_vip_csv = b"County,County Auditor Phone\nCass,701-555-0100\n"
    vv_json = json.dumps(
        {
            "user_ip": "192.0.2.1",
            "data": [{"state": "VA", "equipment": "Optical Scan", "user_ip": "192.0.2.1"}],
        }
    ).encode("utf-8")
    sneaky_ssn_csv = b"County,County Auditor Phone,ssn\nCass,701-555-0100,123-45-6789\n"

    blobs = {
        "raw/mo/FullDataFile.json": mo_tally,
        "raw/or/or_deschutes_precincts.esri.json.gz": esri_gz,
        "raw/census/census_s1810.json": census_json,
        "raw/misc/hidden_pii.json": hidden_pii_json,
        "raw/policy/jloffredo/vrl_bill_database.csv": vrl_csv,
        "raw/gis/oh_franklin_precinct_splits.geojson.gz": oh_geo_gz,
        "raw/vip/nd_vip_2024_general.csv": nd_vip_csv,
        "raw/vv/verified_voting_verifier_2026.json": vv_json,
        "raw/vip/nd_vip_sneaky_ssn.csv": sneaky_ssn_csv,
    }
    client = _FakeR2Client(blobs)

    phase_a_rows = [
        {
            "r2_key": "raw/meta/table.odcs.json",
            "sha256": "0" * 64,
            "source_group": "meta",
            "stored_bytes": 100,
            "route": "json_enr",
            "vendor_hint": "",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/mo/FullDataFile.json",
            "sha256": "1" * 64,
            "source_group": "mo_enr",
            "stored_bytes": len(mo_tally),
            "route": "json_enr",
            "vendor_hint": "",
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/or/or_deschutes_precincts.esri.json.gz",
            "sha256": "2" * 64,
            "source_group": "or_gis",
            "stored_bytes": len(esri_gz),
            "route": "json_enr",
            "vendor_hint": "",
            "license_class": "public_domain_county",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/census/census_s1810.json",
            "sha256": "3" * 64,
            "source_group": "census_api",
            "stored_bytes": len(census_json),
            "route": "json_enr",
            "vendor_hint": "",
            "license_class": "public_domain_federal",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/misc/hidden_pii.json",
            "sha256": "4" * 64,
            "source_group": "misc",
            "stored_bytes": len(hidden_pii_json),
            "route": "json_enr",
            "vendor_hint": "",
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
        },
    ]

    rep_a = run_phase_a_json_structured(
        phase_a_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=350 * 1024 * 1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_a["control_metadata_skipped"] == 1
    assert rep_a["processed_enr_files"] == 1
    assert rep_a["processed_gis_files"] == 1
    assert rep_a["processed_tabular_files"] == 1
    assert rep_a["pii_blocked_count"] == 1
    assert (tmp_path / "silver" / "v1" / "enr" / "enr_tally_and_misc.parquet").is_file()

    phase_b_rows = [
        {
            "r2_key": "raw/policy/jloffredo/vrl_bill_database.csv",
            "sha256": "5" * 64,
            "source_group": "jloffredo_laws",
            "stored_bytes": len(vrl_csv),
            "route": "quarantine_pii_restricted",
            "detected_format": "csv",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "columns_json": json.dumps(["uuid", "state", "GENERAL_VoterID"]),
            "pii_columns_json": json.dumps(["GENERAL_VoterID"]),
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/gis/oh_franklin_precinct_splits.geojson.gz",
            "sha256": "6" * 64,
            "source_group": "oh_gis",
            "stored_bytes": len(oh_geo_gz),
            "route": "quarantine_pii_restricted",
            "detected_format": "geojson",
            "columns_json": json.dumps(["PRECINCT", "created_user", "last_edited_user"]),
            "pii_columns_json": json.dumps(["created_user", "last_edited_user"]),
            "license_class": "public_domain_county",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/vip/nd_vip_2024_general.csv",
            "sha256": "7" * 64,
            "source_group": "nd_vip",
            "stored_bytes": len(nd_vip_csv),
            "route": "quarantine_pii_restricted",
            "detected_format": "csv",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "columns_json": json.dumps(["County", "County Auditor Phone"]),
            "pii_columns_json": json.dumps(["County Auditor Phone"]),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/vv/verified_voting_verifier_2026.json",
            "sha256": "8" * 64,
            "source_group": "verified_voting",
            "stored_bytes": len(vv_json),
            "route": "quarantine_pii_restricted",
            "detected_format": "json",
            "columns_json": json.dumps(["user_ip", "data"]),
            "pii_columns_json": json.dumps(["user_ip"]),
            "license_class": "open_academic_civic",
            "quarantine_reason": "",
        },
        # Planted negative controls that MUST stay quarantined!
        {
            "r2_key": "raw/nc/provisional_20241105.txt",
            "sha256": "9" * 64,
            "source_group": "nc_provisional",
            "stored_bytes": 100,
            "route": "quarantine_pii_restricted",
            "detected_format": "tsv",
            "columns_json": json.dumps(["full_name", "res_addr_street", "phone_num"]),
            "pii_columns_json": json.dumps(["full_name", "res_addr_street", "phone_num"]),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/nc/RegistrationRepair.csv",
            "sha256": "a" * 64,
            "source_group": "nc_registration_repair",
            "stored_bytes": 100,
            "route": "quarantine_pii_restricted",
            "detected_format": "csv",
            "columns_json": json.dumps(["Full Name", "NCID #"]),
            "pii_columns_json": json.dumps(["Full Name", "NCID #"]),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        {
            "r2_key": "raw/ny/ny_socrata_contributions.json",
            "sha256": "b" * 64,
            "source_group": "ny_socrata_contributions",
            "stored_bytes": 100,
            "route": "quarantine_pii_restricted",
            "detected_format": "json",
            "columns_json": json.dumps(["flng_ent_first_name"]),
            "pii_columns_json": json.dumps(["flng_ent_first_name"]),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
        # Post-parse defense-in-depth negative control: catalog only listed benign cols,
        # but actual file contains an unprobed `ssn` column -> MUST stay quarantined!
        {
            "r2_key": "raw/vip/nd_vip_sneaky_ssn.csv",
            "sha256": "c" * 64,
            "source_group": "nd_vip",
            "stored_bytes": len(sneaky_ssn_csv),
            "route": "quarantine_pii_restricted",
            "detected_format": "csv",
            "delimiter": ",",
            "header_row_index": 0,
            "encoding": "utf-8",
            "columns_json": json.dumps(["County", "County Auditor Phone"]),
            "pii_columns_json": json.dumps(["County Auditor Phone"]),
            "license_class": "public_domain_state",
            "quarantine_reason": "",
        },
    ]

    rep_b = run_phase_b_pii_rescues(
        phase_b_rows,
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=350 * 1024 * 1024,
        upload=False,
        keep_local=True,
        resume=False,
        extra_quarantine={},
    )
    assert rep_b["rescued_gis_files"] == 1
    assert rep_b["rescued_tabular_files"] == 3
    assert rep_b["still_quarantined_pii_count"] == 4
    quarantined_keys = {q["r2_key"] for q in rep_b["still_quarantined_pii"]}
    assert quarantined_keys == {
        "raw/nc/provisional_20241105.txt",
        "raw/nc/RegistrationRepair.csv",
        "raw/ny/ny_socrata_contributions.json",
        "raw/vip/nd_vip_sneaky_ssn.csv",
    }

    # Verify --resume skips already-verified Phase B files without re-downloading.
    downloads_before = len(client.download_calls)
    rep_b_resume = run_phase_b_pii_rescues(
        phase_b_rows[:4],
        client=client,  # type: ignore[arg-type]
        stage_dir=tmp_path,
        max_bytes=350 * 1024 * 1024,
        upload=False,
        keep_local=True,
        resume=True,
        extra_quarantine={},
    )
    assert rep_b_resume["resumed_files"] == 4
    assert len(client.download_calls) == downloads_before

    # Verify EVERY receipt has zero private host paths.
    receipts = sorted((tmp_path / "silver" / "v1").rglob("*.sha256.json"))
    assert len(receipts) >= 7
    for rec_p in receipts:
        assert_no_private_leaks(json.loads(rec_p.read_text(encoding="utf-8")), label=rec_p.name)

    # Verify Phase 3 pre-pin blind audit gate PASSES with ZERO P0 failures!
    audit = audit_silver_directory(tmp_path / "silver" / "v1", sample_size=20, seed=42)
    assert audit["verdict"] == "PASS", audit["p0_failures"]
    assert audit["p0_failure_count"] == 0


def test_cli_help_smoke() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "r2_silver_intake.cli.normalize_r2_json_and_rescues", "--help"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--schema-catalog" in proc.stdout
    assert "--resume" in proc.stdout
    assert "--max-file-mib" in proc.stdout
