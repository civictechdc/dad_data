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


def test_non_mercator_state_plane_crs_reprojection_and_geojson_crs() -> None:
    """Reproject non-Mercator state-plane CRS (EPSG:6428, 2264, 2868, 3424) via DuckDB Spatial."""
    import duckdb

    from r2_silver_intake.intake.adapters.geojson import parse_geojson_features

    con = duckdb.connect(":memory:")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    cases = [
        ("EPSG:6428", -104.9903, 39.7392),  # CO Denver
        ("EPSG:2264", -78.6382, 35.7796),  # NC Raleigh
        ("EPSG:2868", -112.0740, 33.4484),  # AZ Phoenix
        ("EPSG:3424", -74.7429, 40.2171),  # NJ Trenton
    ]
    for epsg, expected_lon, expected_lat in cases:
        wkid = int(epsg.split(":")[1])
        x, y = con.execute(
            f"SELECT ST_X(p), ST_Y(p) FROM ("
            f"SELECT ST_Transform(ST_Point({expected_lon}, {expected_lat}), "
            f"'EPSG:4326', '{epsg}', true) AS p)"
        ).fetchone()
        esri_payload = {
            "spatialReference": {"wkid": wkid},
            "features": [
                {
                    "attributes": {"OBJECTID": 1, "NAME": epsg},
                    "geometry": {"x": x, "y": y},
                }
            ],
        }
        df = parse_esri_json_to_geojson_df(
            json.dumps(esri_payload).encode("utf-8"),
            source_r2_key=f"raw/gis/test_{wkid}.esri.json",
        )
        assert len(df) == 1
        assert bool(df.loc[0, "coords_valid"]) is True
        assert math.isclose(float(df.loc[0, "centroid_lon"]), expected_lon, abs_tol=1e-4)
        assert math.isclose(float(df.loc[0, "centroid_lat"]), expected_lat, abs_tol=1e-4)

    # GeoJSON FeatureCollection with URN CRS EPSG::6428
    x_co, y_co = con.execute(
        "SELECT ST_X(p), ST_Y(p) FROM ("
        "SELECT ST_Transform(ST_Point(-104.9903, 39.7392), 'EPSG:4326', 'EPSG:6428', true) AS p)"
    ).fetchone()
    con.close()
    gj_co = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::6428"}},
        "features": [
            {
                "type": "Feature",
                "id": "co-1",
                "properties": {"county": "Denver"},
                "geometry": {"type": "Point", "coordinates": [x_co, y_co]},
            }
        ],
    }
    df_gj = parse_geojson_features(gj_co, source_r2_key="raw/co/denver_6428.geojson")
    assert len(df_gj) == 1
    assert bool(df_gj.loc[0, "coords_valid"]) is True
    assert math.isclose(float(df_gj.loc[0, "lon_min"]), -104.9903, abs_tol=1e-4)
    assert math.isclose(float(df_gj.loc[0, "lat_min"]), 39.7392, abs_tol=1e-4)


def test_arcgis_exceeded_transfer_limit_flagged_as_source_gap() -> None:
    from r2_silver_intake.intake.adapters.json_structured import detect_arcgis_truncation

    payload = {
        "exceededTransferLimit": True,
        "features": [
            {
                "attributes": {"OBJECTID": 1},
                "geometry": {"x": -77.03, "y": 38.90},
            },
            {
                "attributes": {"OBJECTID": 2},
                "geometry": {"x": -77.04, "y": 38.91},
            },
        ],
    }
    df = parse_esri_json_to_geojson_df(
        json.dumps(payload).encode("utf-8"),
        source_r2_key="raw/dc/truncated_layer.esri.json",
    )
    assert df.attrs.get("exceeded_transfer_limit") is True
    gaps = df.attrs.get("source_gaps") or []
    assert len(gaps) == 1
    assert gaps[0]["gap_reason"] == "incomplete_acquisition"
    assert gaps[0]["observed_count"] == 2
    assert gaps[0]["exceeded_transfer_limit"] is True

    assert (
        detect_arcgis_truncation({"features": []}, source_r2_key="raw/ok.json", feature_count=0)
        is None
    )


def test_state_bbox_guard_dedup_and_odcs_p0_coords_rule() -> None:
    import duckdb

    from r2_silver_intake.intake.adapters.geojson import (
        deduplicate_gis_features,
        validate_state_bbox,
    )

    def _row(rk: str, fid: str, lon: float, lat: float, props: dict[str, Any]) -> dict[str, Any]:
        return {
            "source_r2_key": rk,
            "source_sha256": "0" * 64,
            "feature_index": 0,
            "feature_id": fid,
            "geometry_type": "Point",
            "lon_min": lon,
            "lat_min": lat,
            "lon_max": lon,
            "lat_max": lat,
            "centroid_lon": lon,
            "centroid_lat": lat,
            "coords_valid": True,
            "properties_json": json.dumps(props),
            "geometry_json": json.dumps({"type": "Point", "coordinates": [lon, lat]}),
        }

    # NM typo (lon=+106.5, lat=5.08) MUST fail with out_of_us_bbox!
    df_nm_bad = pd.DataFrame([_row("nm.geojson", "1", 106.5, 5.08, {"name": "typo"})])
    res_nm = validate_state_bbox(df_nm_bad, state_abbr="NM")
    assert res_nm["valid"] is False
    assert res_nm["reason"] == "out_of_us_bbox"

    # Single-state swap: MN ISD 314 coords tagged as WY MUST fail with zero_state_match_swap:WY!
    df_wy_swap = pd.DataFrame([_row("wy.geojson", "1", -94.68, 46.52, {"district": "ISD 314"})])
    res_wy = validate_state_bbox(df_wy_swap, state_abbr="WY")
    assert res_wy["valid"] is False
    assert res_wy["reason"] == "zero_state_match_swap:WY"

    # Multi-state US superset (e.g., 43-state VTDs tagged CO) passes with warning!
    df_co_superset = pd.DataFrame(
        [
            _row("vtd.geojson", "1", -104.99, 39.74, {"st": "CO"}),
            _row("vtd.geojson", "2", -74.00, 40.71, {"st": "NY"}),
            _row("vtd.geojson", "3", -118.24, 34.05, {"st": "CA"}),
            _row("vtd.geojson", "4", -87.63, 41.88, {"st": "IL"}),
            _row("vtd.geojson", "5", -95.37, 29.76, {"st": "TX"}),
        ]
    )
    res_co = validate_state_bbox(df_co_superset, state_abbr="CO")
    assert res_co["valid"] is True
    assert res_co["multi_state_superset"] is True
    assert res_co["warning"] == "multi_state_superset:CO"
    assert res_co["in_state_rows"] == 1
    assert res_co["in_us_rows"] == 5
    assert res_co["in_us_ratio"] == 1.0
    assert res_co["reason"] == ""
    assert {"CO", "NY", "CA", "IL", "TX"}.issubset(set(res_co["distinct_states_hit"]))

    # Alaska antimeridian crossing (Aleutian islands on both sides of +/-180) MUST pass!
    df_ak = pd.DataFrame(
        [
            _row("ak.geojson", "1", -176.6, 51.9, {"island": "Adak"}),
            _row("ak.geojson", "2", 172.9, 52.8, {"island": "Attu"}),
            _row("ak.geojson", "3", -149.9, 61.2, {"city": "Anchorage"}),
        ]
    )
    assert validate_state_bbox(df_ak, state_abbr="AK")["valid"] is True

    # Hawaii, DC, territories, and explicitly multi-state datasets MUST pass!
    for st, lon, lat in [
        ("HI", -157.85, 21.30),
        ("DC", -77.03, 38.90),
        ("PR", -66.10, 18.46),
        ("GU", 144.79, 13.44),
        ("VI", -64.93, 18.34),
        ("AS", -170.70, -14.27),
        ("MP", 145.75, 15.18),
    ]:
        df_st = pd.DataFrame([_row(f"{st}.geojson", "1", lon, lat, {})])
        assert validate_state_bbox(df_st, state_abbr=st)["valid"] is True, st

    df_multi = pd.DataFrame(
        [
            _row("us.geojson", "1", -74.0, 40.7, {"st": "NY"}),
            _row("us.geojson", "2", -118.2, 34.0, {"st": "CA"}),
            _row("us.geojson", "3", 172.9, 52.8, {"st": "AK"}),
            _row("us.geojson", "4", -66.1, 18.46, {"st": "PR"}),
        ]
    )
    assert validate_state_bbox(df_multi, is_multi_state=True)["valid"] is True

    # Deterministic sibling GIS dedup removes duplicate features across sibling files.
    df_dup = pd.DataFrame(
        [
            _row("al_part1.geojson", "f1", -86.8, 33.5, {"b": 2, "a": 1}),
            _row("al_part2.geojson", "f1", -86.8, 33.5, {"a": 1, "b": 2}),
            _row("al_part2.geojson", "f2", -86.9, 33.6, {"a": 3, "b": 4}),
        ]
    )
    deduped, removed = deduplicate_gis_features(df_dup)
    assert removed == 1
    assert len(deduped) == 2
    assert list(deduped["feature_index"]) == [0, 1]

    # Verify silver_geojson.odcs.json P0 rule catches coords_valid=FALSE on non-empty geometry.
    contract_path = (
        Path(__file__).resolve().parents[1]
        / "r2_silver_intake"
        / "intake"
        / "contracts"
        / "silver_geojson.odcs.json"
    )
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    rules = {q["id"]: q["query"] for q in contract["schema"][0]["quality"]}
    assert "geojson-coords-valid-for-nonempty-geometry" in rules
    sql = rules["geojson-coords-valid-for-nonempty-geometry"].replace("${table}", "t")
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (geometry_type VARCHAR, coords_valid BOOLEAN)")
    con.execute("INSERT INTO t VALUES ('', FALSE), ('Point', TRUE), ('Polygon', FALSE)")
    assert con.execute(sql).fetchone()[0] == 1
    con.close()


def test_json_control_harvest_summary_paths_topojson_multistate_and_bloat_guard() -> None:
    # 1. harvest_summary*.json recognized as control metadata
    for key in (
        "raw/w1/harvest_summary.json",
        "raw/w1/harvest_summary_tier5.json",
        "raw/w1/_harvest_summary.json",
        "raw/w1/tier2_harvest_summary.json",
    ):
        assert is_control_metadata_json(key) is True, key

    # 2. BEAAPI.Results.ParamValue
    bea_param = {
        "BEAAPI": {
            "Results": {
                "ParamValue": [
                    {"Key": "00000", "Desc": "United States"},
                    {"Key": "01000", "Desc": "Alabama"},
                ]
            }
        }
    }
    df_bp = parse_structured_json_table(bea_param, source_r2_key="raw/bea/params.json")
    assert len(df_bp) == 2
    assert list(df_bp["key"]) == ["00000", "01000"]

    # 3. FVAP reportsData.data
    fvap = {
        "reportsData": {
            "meta": {"year": 2024},
            "data": [
                {"state": "VA", "ballots_returned": 1000},
                {"state": "MD", "ballots_returned": 900},
            ],
        }
    }
    df_fvap = parse_structured_json_table(fvap, source_r2_key="raw/fvap/reports.json")
    assert len(df_fvap) == 2
    assert set(df_fvap["state"]) == {"VA", "MD"}

    # 4. DE traffic history wrapper
    de_hist = {"station": "S1", "history": [{"ts": "2024-01-01", "wait_min": 5}]}
    df_de = parse_structured_json_table(de_hist, source_r2_key="raw/de/traffic.json")
    assert len(df_de) == 1
    assert df_de["wait_min"].iloc[0] == "5"

    # 5. TopoJSON Topology classified as esri_gis and parsed to GeoJSON + tabular rows
    topo = {
        "type": "Topology",
        "transform": {"scale": [0.001, 0.001], "translate": [-77.0, 38.0]},
        "objects": {
            "districts": {
                "type": "GeometryCollection",
                "geometries": [
                    {
                        "type": "Polygon",
                        "id": "D1",
                        "properties": {"name": "District 1"},
                        "arcs": [[0]],
                    }
                ],
            }
        },
        "arcs": [[[0, 0], [100, 0], [0, 100], [-100, -100]]],
    }
    raw_topo = json.dumps(topo).encode("utf-8")
    assert classify_json_payload(raw_topo, r2_key="raw/gis/districts.topo.json") == "esri_gis"
    df_topo_gis = parse_esri_json_to_geojson_df(
        raw_topo, source_r2_key="raw/gis/districts.topo.json"
    )
    assert len(df_topo_gis) == 1
    assert df_topo_gis.loc[0, "geometry_type"] == "Polygon"
    assert bool(df_topo_gis.loc[0, "coords_valid"]) is True
    assert math.isclose(float(df_topo_gis.loc[0, "lon_min"]), -77.0, abs_tol=1e-4)
    assert math.isclose(float(df_topo_gis.loc[0, "lat_max"]), 38.1, abs_tol=1e-4)
    df_topo_tab = parse_structured_json_table(topo, source_r2_key="raw/gis/districts.topo.json")
    assert len(df_topo_tab) == 1
    assert df_topo_tab["name"].iloc[0] == "District 1"

    # 6. Homogeneous multi-state dict concatenates ALL states instead of picking only 1!
    multi_state = {
        "AL": [{"county": "Autauga", "votes": 100}, {"county": "Baldwin", "votes": 200}],
        "CA": [{"county": "Alameda", "votes": 300}],
        "TX": [{"county": "Travis", "votes": 400}],
    }
    df_ms = parse_structured_json_table(multi_state, source_r2_key="raw/tier5/states.json")
    assert len(df_ms) == 4
    assert set(df_ms["partition_key"]) == {"AL", "CA", "TX"}

    # 7. Step 8 fallback rejects >10 KB nested JSON cell in 1-row output!
    oversized_single = {
        "meta": "openstates_dump",
        "blob": {"items": "x" * 12_000},
    }
    with pytest.raises(ValueError, match="oversized_single_row_json_blob"):
        parse_structured_json_table(oversized_single, source_r2_key="raw/os/blob.json")


def test_antimeridian_centroid_geometry_collection_and_empty_coords() -> None:
    """AK Aleutians [0, 360) centroid, GeometryCollection recursion, and empty geometry_type."""
    from r2_silver_intake.intake.adapters.geojson import parse_geojson_features

    # Aleutians West MultiPoint spanning +172.9 (Attu) and -176.6 (Adak):
    # naive mean would be (-176.6 + 172.9)/2 = -1.85; [0,360) mean is 178.15!
    ak_gj = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": "aleutians",
                "properties": {"name": "Aleutians West"},
                "geometry": {
                    "type": "MultiPoint",
                    "coordinates": [[172.9, 52.8], [-176.6, 51.9]],
                },
            },
            {
                "type": "Feature",
                "id": "empty_poly",
                "properties": {"name": "Empty"},
                "geometry": {"type": "Polygon", "coordinates": []},
            },
            {
                "type": "Feature",
                "id": "gc_feat",
                "properties": {"name": "Collection"},
                "geometry": {
                    "type": "GeometryCollection",
                    "geometries": [
                        {"type": "Point", "coordinates": [173.0, 52.5]},
                        {"type": "Point", "coordinates": [-177.0, 52.1]},
                    ],
                },
            },
            {
                "type": "Feature",
                "id": "gc_empty",
                "properties": {"name": "EmptyCollection"},
                "geometry": {"type": "GeometryCollection", "geometries": []},
            },
        ],
    }

    df_gj = parse_geojson_features(ak_gj, source_r2_key="raw/ak/aleutians.geojson")
    assert len(df_gj) == 4
    # MultiPoint Aleutians centroid near +178.15 (NOT -1.85)
    assert abs(float(df_gj.loc[0, "centroid_lon"])) > 175.0
    assert math.isclose(float(df_gj.loc[0, "centroid_lon"]), 178.15, abs_tol=1e-4)
    assert bool(df_gj.loc[0, "coords_valid"]) is True
    # Empty Polygon emits geometry_type == "" (no ODCS false-fail)
    assert df_gj.loc[1, "geometry_type"] == ""
    assert bool(df_gj.loc[1, "coords_valid"]) is False
    # GeometryCollection recurses geometries and uses antimeridian-safe centroid (178.0)
    assert df_gj.loc[2, "geometry_type"] == "GeometryCollection"
    assert bool(df_gj.loc[2, "coords_valid"]) is True
    assert math.isclose(float(df_gj.loc[2, "centroid_lon"]), 178.0, abs_tol=1e-4)
    # Empty GeometryCollection emits geometry_type == ""
    assert df_gj.loc[3, "geometry_type"] == ""
    assert bool(df_gj.loc[3, "coords_valid"]) is False

    # Same guarantees in parse_esri_json_to_geojson_df
    df_esri = parse_esri_json_to_geojson_df(ak_gj, source_r2_key="raw/ak/aleutians.esri.json")
    assert len(df_esri) == 4
    assert math.isclose(float(df_esri.loc[0, "centroid_lon"]), 178.15, abs_tol=1e-4)
    assert df_esri.loc[1, "geometry_type"] == ""
    assert df_esri.loc[2, "geometry_type"] == "GeometryCollection"
    assert math.isclose(float(df_esri.loc[2, "centroid_lon"]), 178.0, abs_tol=1e-4)
    assert df_esri.loc[3, "geometry_type"] == ""

    # Reproject non-WGS84 GeometryCollection via DuckDB Spatial
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    x, y = con.execute(
        "SELECT ST_X(p), ST_Y(p) FROM ("
        "SELECT ST_Transform(ST_Point(-104.9903, 39.7392), 'EPSG:4326', 'EPSG:3857', true) AS p)"
    ).fetchone()
    con.close()
    gc_3857 = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
        "features": [
            {
                "type": "Feature",
                "id": "gc-3857",
                "properties": {"name": "Denver"},
                "geometry": {
                    "type": "GeometryCollection",
                    "geometries": [{"type": "Point", "coordinates": [x, y]}],
                },
            }
        ],
    }
    df_gc_reproj = parse_geojson_features(gc_3857, source_r2_key="raw/co/gc_3857.geojson")
    assert bool(df_gc_reproj.loc[0, "coords_valid"]) is True
    assert math.isclose(float(df_gc_reproj.loc[0, "centroid_lon"]), -104.9903, abs_tol=1e-4)
    assert math.isclose(float(df_gc_reproj.loc[0, "centroid_lat"]), 39.7392, abs_tol=1e-4)


def test_topojson_pii_gate_and_arcgis_service_catalog_classification() -> None:
    """TopoJSON PII keys unwrapped in extract_json_property_keys; ArcGIS catalogs -> control."""
    from r2_silver_intake.intake.adapters.json_structured import extract_json_property_keys

    topo_pii = {
        "type": "Topology",
        "objects": {
            "voters": {
                "type": "GeometryCollection",
                "geometries": [
                    {
                        "type": "Point",
                        "coordinates": [-77.0, 38.9],
                        "properties": {"voter_id": "12345", "ssn": "123-45-6789"},
                    }
                ],
            }
        },
        "arcs": [],
    }
    keys = extract_json_property_keys(topo_pii)
    assert "voter_id" in keys
    assert "ssn" in keys

    # ArcGIS Feature/Map Service catalogs classify as control_metadata (NOT esri_gis).
    svc_dir = {
        "currentVersion": 11.1,
        "services": [
            {"name": "Precincts", "type": "FeatureServer"},
            {"name": "Basemap", "type": "MapServer"},
        ],
    }
    assert classify_json_payload(json.dumps(svc_dir).encode(), r2_key="raw/gis/services.json") == (
        "control_metadata"
    )
    svc_item = {
        "type": "Feature Service",
        "url": "https://services.example.gov/arcgis/rest/services/Precincts/FeatureServer",
    }
    assert (
        classify_json_payload(json.dumps(svc_item).encode(), r2_key="raw/gis/item.json")
        == "control_metadata"
    )
    map_item = {
        "type": "Map Service",
        "url": "https://maps.example.gov/arcgis/rest/services/Districts/MapServer",
    }
    assert (
        classify_json_payload(json.dumps(map_item).encode(), r2_key="raw/gis/map.json")
        == "control_metadata"
    )


def test_multistate_dict_metadata_first_bea_single_dict_and_enr_institutional_rules() -> None:
    """Step 5b skips metadata list, BEA wraps single dict, ENR applies M1 rules."""
    from r2_silver_intake.intake.adapters.json_structured import (
        _infer_jurisdiction_level,
    )

    # 1. Multi-state dict where list_entries[0] is an unrelated metadata list!
    ms_with_meta = {
        "metadata": [{"schema_version": "2.0", "generated_at": "2024-11-06"}],
        "AL": [{"county": "Autauga", "votes": 100}],
        "CA": [{"county": "Alameda", "votes": 200}],
        "TX": [{"county": "Travis", "votes": 300}],
    }
    df_ms = parse_structured_json_table(ms_with_meta, source_r2_key="raw/tier5/ms_meta.json")
    assert len(df_ms) == 3
    assert set(df_ms["partition_key"]) == {"AL", "CA", "TX"}

    # 2. BEA single-dict wrapper for ParamValue and Data
    bea_single_pv = {
        "BEAAPI": {"Results": {"ParamValue": {"Key": "00000", "Desc": "United States"}}}
    }
    df_pv = parse_structured_json_table(bea_single_pv, source_r2_key="raw/bea/pv_single.json")
    assert len(df_pv) == 1
    assert df_pv["key"].iloc[0] == "00000"
    bea_single_data = {
        "BEAAPI": {
            "Results": [{"Data": {"GeoFips": "01001", "TimePeriod": "2024", "DataValue": "99"}}]
        }
    }
    df_sd = parse_structured_json_table(bea_single_data, source_r2_key="raw/bea/data_single.json")
    assert len(df_sd) == 1
    assert df_sd["geo_fips"].iloc[0] == "01001"

    # 3. M1 institutional rules in _infer_jurisdiction_level
    assert _infer_jurisdiction_level("Matanuska-Susitna Borough", "", state_abbr="AK") == "county"
    assert _infer_jurisdiction_level("House District 12", "", state_abbr="AK") == "local"
    assert _infer_jurisdiction_level("District 5", "", state_abbr="AK") == "local"
    assert _infer_jurisdiction_level("Capitol Planning Region", "", state_abbr="CT") == "county"
    assert _infer_jurisdiction_level("Greenwich town", "", state_abbr="CT") == "local"
    assert _infer_jurisdiction_level("Town of Greenwich", "", state_abbr="CT") == "local"
    assert _infer_jurisdiction_level("Burlington city", "", state_abbr="VT") == "local"
    assert (
        _infer_jurisdiction_level("Chicago Board of Election Commissioners", "", state_abbr="IL")
        == "local"
    )
    assert (
        _infer_jurisdiction_level("DuPage County Election Commission", "", state_abbr="IL")
        == "county"
    )
    assert _infer_jurisdiction_level("City of Richmond", "", state_abbr="VA") == "county"
    assert _infer_jurisdiction_level("Alexandria City", "", state_abbr="VA") == "county"
    assert _infer_jurisdiction_level("Bloomfield township", "", state_abbr="MI") == "local"
    assert _infer_jurisdiction_level("Milwaukee city", "", state_abbr="WI") == "local"
    assert _infer_jurisdiction_level("Missouri", "", state_abbr="MO", state_name="Missouri") == (
        "statewide"
    )
    assert _infer_jurisdiction_level("", "", state_abbr="MO") == "unknown"

    # 4. Blank jurisdiction must NOT default to "STATEWIDE" when no statewide metadata exists!
    blank_j_enr = {
        "Contests": [
            {
                "ContestId": "1",
                "ContestName": "Local Measure",
                "Choices": [{"ChoiceId": "1", "ChoiceName": "Yes", "Votes": 42}],
            }
        ]
    }
    df_bj = parse_tally_enr_json(
        blank_j_enr, source_r2_key="raw/local/measure.json", state_abbr="CA"
    )
    assert df_bj["jurisdiction_name"].iloc[0] == ""
    assert df_bj["jurisdiction_level"].iloc[0] == "unknown"


def test_json_enr_outputs_pass_silver_enr_odcs_gate_on_duckdb(tmp_path: Path) -> None:
    """Verify tally ENR, Clarity summary JSON, and AK House District rows pass silver_enr ODCS."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from r2_silver_intake.intake.adapters.enr import ELECTION_RESULTS_ARROW_SCHEMA
    from r2_silver_intake.intake.silver_odcs_gate import run_silver_odcs_quality_gate

    # 1. Tally ENR with AK House District ("local") + statewide rollup (is_summary=True)
    #    + missing ChoiceId (deterministic synth choice_id) + untrimmed labels.
    ak_tally = {
        "ElectionData": {
            "ElectionName": " 2024 Alaska General ",
            "ElectionDate": " 2024-11-05 ",
            "StateName": "Alaska",
        },
        "ContestData": [
            {
                "ContestId": "ak-gov",
                "ContestName": " Governor ",
                "JurisdictionName": " Alaska ",
                "Choices": [
                    {
                        "ChoiceName": " Candidate A (DEM) ",
                        "TotalVotes": 1000,
                        "VoteTypes": [
                            {"Name": "Election Day", "Votes": 600},
                            {"Name": "Absentee", "Votes": 400},
                        ],
                    }
                ],
            },
            {
                "ContestId": "ak-gov",
                "ContestName": " Governor ",
                "JurisdictionName": " House District 12 ",
                "Choices": [
                    {"ChoiceName": " Candidate A (DEM) ", "TotalVotes": 250},
                    {"ChoiceName": " Write-In ", "TotalVotes": 15},
                ],
            },
        ],
    }
    df_ak = parse_tally_enr_json(
        ak_tally,
        source_r2_key="raw/ak/FullDataFile.json",
        source_sha256="a" * 64,
        state_abbr="AK",
    )
    assert list(df_ak.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert len(df_ak) == 4
    hd_rows = df_ak.loc[df_ak["jurisdiction_name"] == "House District 12"]
    assert set(hd_rows["jurisdiction_level"]) == {"local"}
    assert bool((~hd_rows["is_summary"]).all()) is True
    sw_rows = df_ak.loc[df_ak["jurisdiction_name"] == "Alaska"]
    assert set(sw_rows["jurisdiction_level"]) == {"statewide"}
    assert bool(sw_rows["is_summary"].all()) is True
    # Deterministic non-empty choice_id synthesized by enr.finalize_enr_frame
    assert all(str(cid).startswith(("synth:", "writein:")) for cid in df_ak["choice_id"])
    assert (df_ak["election_name"] == "2024 Alaska General").all()
    assert reconcile_vote_type_totals(df_ak) == []

    # 2. Clarity summary.json (is_summary=True via _SUMMARY_VENDORS / explicit flag)
    clarity_sum = {
        "sum": [
            {
                "C": " US Senate ",
                "K": "101",
                "CH": [" Alice ", " Bob "],
                "P": [" DEM ", " REP "],
                "V": [500, 450],
            }
        ],
        "settings": {
            "sequoiaelectiondetails": {
                "electionname": " 2024 Clarity General ",
                "electiondate": "2024-11-05",
                "clientname": " State of Iowa ",
            }
        },
    }
    df_cl = parse_tally_enr_json(
        clarity_sum,
        source_r2_key="raw/ia/summary.json",
        source_sha256="b" * 64,
        state_abbr="IA",
    )
    assert list(df_cl.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert bool(df_cl["is_summary"].all()) is True
    assert set(df_cl["jurisdiction_level"]) == {"statewide"}
    assert reconcile_vote_type_totals(df_cl) == []

    # Write both as canonical Silver Parquet under silver/v1/enr/ and run ODCS gate on DuckDB.
    enr_dir = tmp_path / "silver" / "v1" / "enr"
    enr_dir.mkdir(parents=True, exist_ok=True)
    for name, frame in (("ak_tally.parquet", df_ak), ("ia_clarity.parquet", df_cl)):
        tbl = pa.Table.from_pandas(
            frame, schema=ELECTION_RESULTS_ARROW_SCHEMA, preserve_index=False
        )
        pq.write_table(tbl, enr_dir / name)

    report = run_silver_odcs_quality_gate(
        tmp_path / "silver" / "v1",
        engine="duckdb",
        families=["enr"],
    )
    assert report["verdict"] == "PASS", report.get("failures")
    assert report["families"]["enr"]["failed_rule_count"] == 0
    assert report["families"]["enr"]["unmapped_rule_count"] == 0
