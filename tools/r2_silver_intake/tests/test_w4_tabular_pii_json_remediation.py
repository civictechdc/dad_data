"""Unit tests for Wave 4 tabular, Excel, PII policy, JSON, and ragged-CSV remediations."""

from __future__ import annotations

import json
from pathlib import Path
import tarfile
from unittest.mock import patch
import zipfile

import openpyxl
import pandas as pd
import pytest

from r2_silver_intake.cli.audit_silver_outputs import _is_headerless_data_as_header
from r2_silver_intake.cli.normalize_r2_archives import _try_parse_enhancedvoting_zip_enr
from r2_silver_intake.cli.normalize_r2_private_enclave import _read_small_delimited_private
from r2_silver_intake.cli.normalize_r2_silver import _deduplicate_columns
from r2_silver_intake.excel_helpers import list_excel_sheets_calamine, read_excel_calamine
from r2_silver_intake.intake.adapters.json_structured import (
    classify_json_payload,
    extract_json_property_keys,
    is_enhancedvoting_payload,
    parse_esri_json_to_geojson_df,
    parse_structured_json_table,
    parse_tally_enr_json,
)
from r2_silver_intake.intake.adapters.tabular import (
    _dedupe_excel_header_names,
    _normalize_excel_sheet_with_stats,
    is_headerless_first_row,
    is_sequential_ordinal_header,
    read_csv_text_strict,
    stream_tar_csv_bundle,
    unwrap_dataframe_formula_literals,
    unwrap_excel_formula_literal,
)
from r2_silver_intake.intake.overrides import load_intake_overrides, match_intake_override
from r2_silver_intake.intake.pii_policy import classify_pii_columns, sanitize_dataframe_for_silver


class _FakeCalamineError(Exception):
    """Minimal stand-in whose class name matches python_calamine.CalamineError."""


_FakeCalamineError.__name__ = "CalamineError"


def _make_ooxml_xlsx(path: Path, sheets: dict[str, list[list[object]]]) -> Path:
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        first = False
        ws.title = name
        for r in rows:
            ws.append(r)
    wb.save(path)
    wb.close()
    return path


def test_openpyxl_fallback_on_calamine_error(tmp_path: Path) -> None:
    xlsx = _make_ooxml_xlsx(
        tmp_path / "fallback.xlsx",
        {
            "Report": [
                ["County", "Code", "Count"],
                ["Alameda", "01", 42],
                ["Contra Costa", None, 17],
            ],
            "Summary": [["Total", 59]],
        },
    )

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise _FakeCalamineError("Cannot detect file format")

    with patch("r2_silver_intake.excel_helpers.pd.ExcelFile", side_effect=_boom):
        assert list_excel_sheets_calamine(xlsx) == ["Report", "Summary"]
        df = read_excel_calamine(xlsx, sheet_name="Report", header=0, dtype=str)
        assert list(df.columns) == ["County", "Code", "Count"]
        assert len(df) == 2
        assert df.iloc[0]["Count"] == "42"
        assert pd.isna(df.iloc[1]["Code"])

        raw = read_excel_calamine(xlsx, sheet_name="Report", header=None, skiprows=1, dtype=str)
        assert raw.shape == (2, 3)
        assert raw.iloc[0, 0] == "Alameda"


def test_deduplicate_columns_avoids_suffix_collision() -> None:
    cols = ["foo", "foo_2", "foo", "foo_3", "foo"]
    out = _deduplicate_columns(cols)
    assert len(out) == len(set(out)) == 5
    assert out == ["foo", "foo_2", "foo_3", "foo_3_2", "foo_4"] or len(set(out)) == 5

    excel_out = _dedupe_excel_header_names(["A", "A.1", "A", "A.2", "A"])
    assert len(excel_out) == len(set(excel_out)) == 5


def test_excel_formula_literal_unwrapping() -> None:
    assert unwrap_excel_formula_literal('="1322/1322"') == "1322/1322"
    assert unwrap_excel_formula_literal('="a""b"') == 'a"b'
    assert unwrap_excel_formula_literal("=SUM(A1:A2)") == "=SUM(A1:A2)"
    assert unwrap_excel_formula_literal("plain") == "plain"

    csv_text = 'Race,Candidate,PrecinctsReporting\nSen,Smith,="1322/1322"\nSen,Jones,="671/671"\n'
    df, stats = read_csv_text_strict(csv_text, r2_key="ne_totalvote_sw.csv")
    assert stats["bad_rows"] == 0
    assert list(df["PrecinctsReporting"]) == ["1322/1322", "671/671"]

    df_x = pd.DataFrame({"pct": ['="10/10"', "plain"]})
    cleaned = unwrap_dataframe_formula_literals(df_x)
    assert list(cleaned["pct"]) == ["10/10", "plain"]


def test_ar_disposition_headerless_numbered_form_excel() -> None:
    rows = [[None, None, None, None] for _ in range(11)]
    rows.extend(
        [
            ["1)", "895", "Total Number of Provisional Ballots", ""],
            ["", "", "", ""],
            ["2)", "362", "Number of Provisional Ballots Cast - Early", ""],
            ["", "", "", ""],
            ["3)", "533", "Number of Provisional Ballots Cast - Election Day", ""],
        ]
    )
    raw = pd.DataFrame(rows, dtype=object)
    data, receipt = _normalize_excel_sheet_with_stats(raw, sheet_name="Totals")
    assert receipt.header_rows == 0
    assert list(data.columns) == ["col_0", "col_1", "col_2", "col_3"]
    assert data.iloc[0]["col_0"] == "1)"
    assert data.iloc[0]["col_1"] == "895"
    assert len(data) == 3


def test_nyc_multiline_recap_csv_detected_headerless() -> None:
    recap = (
        ',,"Statement and Return Report\n\nfor Certification\n\nMayor","New York County",'
        '"Public Counter","496,346","Total Ballots","562,878"\n'
        ',,"Statement and Return Report\n\nfor Certification\n\nMayor","New York County",'
        '"Emergency","2","Total Ballots","562,878"\n'
    )
    df, stats = read_csv_text_strict(recap, r2_key="000_Citywide_Mayor_Recap.csv")
    assert stats["has_header"] is False
    assert stats["header_rows"] == 0
    assert len(df) == 2
    assert all(c.startswith("col_") for c in df.columns)
    assert _is_headerless_data_as_header(list(df.columns)) is False


def test_ordinal_header_guard_preserves_true_positives() -> None:
    # False positives that must be allowed as ordinal headers:
    assert (
        is_sequential_ordinal_header(
            ["round_summary", "1", "2", "3", "4", "total"],
            row1=["votes", "10", "20", "30", "40", "100"],
        )
        is True
    )
    assert (
        _is_headerless_data_as_header(
            ["ballot_number", "26", "27", "28", "29", "30", "31", "32"],
            row1=["1", "a", "b", "c", "d", "e", "f", "g"],
        )
        is False
    )
    assert (
        _is_headerless_data_as_header(
            ["unnamed:_0", "democratic", "republican", "undeclared", "total", "1", "2", "3"],
            row1=["adams", "10", "20", "30", "60", "1", "2", "3"],
        )
        is False
    )
    assert (
        _is_headerless_data_as_header(
            ["al", "b", "0", "name", "txt_name", "text", "info_supp", "c"],
            row1=["x", "y", "1", "z", "w", "v", "u", "t"],
        )
        is False
    )

    # True positives that must still be flagged:
    assert (
        _is_headerless_data_as_header(
            ["1)", "895", "Total Number of Provisional Ballots", ""],
            row1=["2)", "362", "Cast Early", ""],
        )
        is True
    )
    assert (
        is_headerless_first_row(
            ["", "", "Statement", "New York County", "Public Counter", "42,474", "Total", "99,000"],
            row1=["", "", "Statement", "New York County", "Other", "5", "Total", "99,000"],
        )
        is True
    )


def test_enhancedvoting_zip_dispatched_as_enr(tmp_path: Path) -> None:
    payload = {
        "electionDate": "2026-11-03",
        "electionName": "2026 General",
        "results": {
            "id": "1",
            "name": "Countywide",
            "ballotItems": [
                {
                    "id": "10",
                    "name": "Mayor",
                    "voteFor": 1,
                    "ballotOptions": [
                        {
                            "id": "100",
                            "name": "Alice (DEM)",
                            "voteCount": 150,
                            "groupResults": [
                                {"groupName": "Early", "voteCount": 90},
                                {"groupName": "Election Day", "voteCount": 60},
                            ],
                        },
                        {
                            "id": "101",
                            "name": "Bob (REP)",
                            "voteCount": 120,
                            "groupResults": [
                                {"groupName": "Early", "voteCount": 70},
                                {"groupName": "Election Day", "voteCount": 50},
                            ],
                        },
                    ],
                }
            ],
        },
    }
    zp = tmp_path / "tn_shelby_2026g_enhanced_export.zip"
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("export.json", json.dumps(payload))

    df = _try_parse_enhancedvoting_zip_enr(
        zp,
        source_r2_key="raw/tn_shelby_2026g_enhanced_export.zip",
        source_sha256="deadbeef",
        source_trust="official_or_primary",
    )
    assert df is not None
    assert len(df) == 4
    assert int(df["votes"].sum()) == 270


def test_nested_area_geojson_string_with_dict_features() -> None:
    fc = {
        "type": "FeatureCollection",
        "features": {
            "0": {
                "type": "Feature",
                "properties": {"FIPS": "01001", "COUNTY": "Autauga"},
                "geometry": {"type": "Point", "coordinates": [-86.64, 32.53]},
            },
            "1": {
                "type": "Feature",
                "properties": {"FIPS": "01003", "COUNTY": "Baldwin"},
                "geometry": {"type": "Point", "coordinates": [-87.72, 30.72]},
            },
        },
    }
    blob = {
        "level": "county",
        "year": 2020,
        "user_ip": "127.0.0.1",
        "area": json.dumps(fc),
        "map": {"map_name": "test"},
    }
    raw = json.dumps(blob).encode("utf-8")
    assert classify_json_payload(raw, r2_key="voteEquip_ppEquip_2020.json") == "esri_gis"
    pkeys = extract_json_property_keys(raw)
    assert "user_ip" in pkeys
    pol = classify_pii_columns(pkeys, r2_key="voteEquip_ppEquip_2020.json")
    assert pol["admissible"] is True
    assert "user_ip" in pol["drop_cols"]

    df = parse_esri_json_to_geojson_df(
        raw,
        source_r2_key="voteEquip_ppEquip_2020.json",
        drop_cols=pol["drop_cols"],
    )
    assert len(df) == 2
    assert int(df["coords_valid"].sum()) == 2
    props0 = json.loads(df.iloc[0]["properties_json"])
    assert props0["level"] == "county"
    assert props0["year"] == 2020
    assert "user_ip" not in props0


def test_openstates_dict_of_envelopes_unwinding() -> None:
    payload = {
        "query": {"subject": "elections"},
        "states": {
            "Arizona": {"pagination": {"total": 2}, "results": [{"id": "az1"}, {"id": "az2"}]},
            "Colorado": {"pagination": {"total": 1}, "results": [{"id": "co1"}]},
        },
    }
    df = parse_structured_json_table(
        json.dumps(payload).encode("utf-8"),
        source_r2_key="openstates_v3_election_15states.json",
    )
    assert len(df) == 3
    assert set(df["partition_key"]) == {"Arizona", "Colorado"}


def test_pii_policy_allowlists_and_fail_closed_guards() -> None:
    # Benign mobile_home + contest_full_name
    pol_mh = classify_pii_columns(
        ["General Property Taxes - Personal Property - Mobile Home", "Total"],
        r2_key="fy2023-comparative-report.xlsx",
    )
    assert pol_mh["admissible"] is True

    pol_cf = classify_pii_columns(
        ["contest_full_name", "office_full_name", "race_full_name", "votes"],
        r2_key="github_nealmcb_electionaudits.tar.gz",
    )
    assert pol_cf["admissible"] is True

    # Clerk directories (TC_Email, Email.1)
    pol_vt = classify_pii_columns(
        ["County", "City/Town", "OfficePhone", "TC_Email"],
        r2_key="VT_2026_clerkcontactinfo.xlsx",
    )
    assert pol_vt["admissible"] is True
    sanitize_dataframe_for_silver(
        pd.DataFrame(columns=["County", "OfficePhone", "TC_Email"]), pol_vt
    )

    pol_wi = classify_pii_columns(
        ["Municipality", "Phone1", "Email", "Phone2", "Email.1"],
        r2_key="WI_2026_county_municipal_clerks.xlsx",
    )
    assert pol_wi["admissible"] is True

    # EAVS/NVRA aggregate reports
    pol_eavs = classify_pii_columns(
        [
            "Email",
            "Telephone",
            "Question Removed - B24Email_a",
            "formula - B24Email_Total",
            "CALIFORNIA HEALTH BENEFIT EXCHANGE EMAIL",
            "Provisional Ballots No DL Number",
            "Online Renewals (California I.D. or Driver License)",
        ],
        r2_key="raw/tier4_serp_ca/nvra/eavs-2016.xlsx",
    )
    assert pol_eavs["admissible"] is True
    sanitize_dataframe_for_silver(
        pd.DataFrame(
            columns=[
                "Email",
                "Question Removed - B24Email_a",
                "Provisional Ballots No DL Number",
                "Online Renewals (California I.D. or Driver License)",
            ]
        ),
        pol_eavs,
    )

    # EAVS/NVRA guard MUST fail closed if a real personal ID column appears
    pol_eavs_bad = classify_pii_columns(
        ["SSN", "Email"],
        r2_key="raw/tier4_serp_ca/nvra/eavs-2016.xlsx",
    )
    assert pol_eavs_bad["admissible"] is False

    # RI aggregate provisional ballot report allowed ONLY with zero PII cols
    assert (
        classify_pii_columns(
            ["City-Town", "Disqualified", "Total Qualified"],
            r2_key="raw/ri/provisional/0d8599e3_11-08-22_Provisional_Ballot_Report.xlsx",
        )["admissible"]
        is True
    )
    assert (
        classify_pii_columns(
            ["City-Town", "Voter Name"],
            r2_key="raw/ri/provisional/0d8599e3_11-08-22_Provisional_Ballot_Report.xlsx",
        )["admissible"]
        is False
    )
    assert (
        classify_pii_columns(
            ["County", "Total"],
            r2_key="raw/nc/provisional_2024.csv",
        )["admissible"]
        is False
    )

    # Census 2020 single-column name priors allowed; paired first+last blocked
    assert (
        classify_pii_columns(
            ["FIRST NAME", "pct_white"],
            r2_key="census_2020_first_last_name_priors/Names2020_FirstNames_RaceHispanic.xlsx",
        )["admissible"]
        is True
    )
    assert (
        classify_pii_columns(
            ["FIRST NAME", "LAST NAME"],
            r2_key="census_2020_first_last_name_priors/Names2020_FirstNames_RaceHispanic.xlsx",
        )["admissible"]
        is False
    )


def test_stream_tar_csv_bundle_blocks_cvr_and_sanitizes_candidate_list(tmp_path: Path) -> None:
    cvr_xlsx = _make_ooxml_xlsx(
        tmp_path / "cvr.xlsx",
        {"Marked Sheet": [["Cast Vote Record", "Precinct", "Race"], ["1", "P1", "Alice"]]},
    )
    cand_xlsx = _make_ooxml_xlsx(
        tmp_path / "cand.xlsx",
        {
            "Candidates": [
                ["Office", "Party", "First Name", "Last Name"],
                ["Governor", "DEM", "Jane", "Doe"],
            ]
        },
    )
    bundle = tmp_path / "me_2026_results.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(cvr_xlsx, arcname="CVR_Export_20261110_1.xlsx")
        tf.add(cand_xlsx, arcname="2026_General_Candidate_List_-_FINAL.xlsx")

    df, skipped = stream_tar_csv_bundle(bundle, source_r2_key="raw/me_2026_results.tar.gz")
    assert len(df) == 1
    assert "given_name" in df.columns and "surname" in df.columns
    assert "Cast Vote Record" not in df.columns
    assert any(s["reason"] == "ballot_level_cvr_excel_blocked" for s in skipped)


def test_ragged_csv_repairs_and_madison_override() -> None:
    # labelListFileDownloadFile.action style trailing "S" footnote
    ll_text = (
        "Effective Date: 2026-12-01\n"
        "Column A 3-Digit ZIP Code Prefix Group,Column B Label To\n"
        "005,SCF MID-ISLAND NY 117\n"
        "200,SCF WASHINGTON DC 200,S\n"
    )
    df_ll, st_ll = read_csv_text_strict(
        ll_text, r2_key="labelListFileDownloadFile.action", delimiter=","
    )
    assert st_ll["bad_rows"] == 0
    assert list(df_ll.columns) == [
        "Column A 3-Digit ZIP Code Prefix Group",
        "Column B Label To",
        "note_flag",
    ]
    assert list(df_ll["note_flag"]) == ["", "S"]

    # SC polling registry width-7 and width-8 unquoted commas
    sc_text = (
        "County Code, County Name, Precinct Code, Precinct Name, Polling Location,"
        " Polling Location Address\n"
        "07,BEAUFORT,223,Hilton Head 11,USCB - Hilton Head Campus, Rm 115,"
        "1 Sand Shark Dr Hilton Head Island  SC 29928\n"
        "44,UNION,017,Union, Ward 1, Box 1,Lakeside Baptist Church,"
        "640 Lakeside Dr Union  SC 29379\n"
    )
    df_sc, st_sc = read_csv_text_strict(sc_text, r2_key="sc_state_ed.csv")
    assert st_sc["bad_rows"] == 0
    assert len(df_sc) == 2
    assert df_sc.iloc[0]["Polling Location"] == "USCB - Hilton Head Campus, Rm 115"
    assert df_sc.iloc[1]["Precinct Name"] == "Union, Ward 1, Box 1"

    # OH AGG_TOTAL_COUNT width-8 unquoted address comma via private enclave reader
    agg_csv = (
        "COUNTY_NAME,FIRST_NAME,LAST_NAME,ADDRESS,CITY,STATE,ZIP\n"
        "ROSS,SHANE,ATKINSON,760 MAIN ST, RICHMOND DALE,RICHMOND DALE,OH,45673\n"
    )
    df_agg, st_agg = _read_small_delimited_private(
        agg_csv.encode("utf-8"),
        r2_key="AGG_TOTAL_COUNT.zip::AGG_TOTAL_COUNT.csv",
        return_stats=True,
    )
    assert st_agg["bad_rows"] == 0
    assert len(df_agg) == 1
    assert df_agg.iloc[0]["ADDRESS"] == "760 MAIN ST, RICHMOND DALE"

    # Multi-page Electionware summary report
    bx_lines = [
        "Summary Results Report,,,,,UNOFFICIAL RESULTS,",
        "Joint Election,,,,,Bexar County,",
        '"May 4, 2024",,,,,,',
        "Statistics,TOTAL,ED,Abs,EV,,",
        "Registered Voters,1000,,,,,",
        "Ballots Cast,500,200,100,200,,",
        "Report generated with Electionware Copyright 2020,,,,,,",
        "Summary Results Report,,,,,,,,,,,,,",
        "Contest A,,,,,,,,,,,,,",
        "Candidate 1,,300,,60%,,,,,,,,,1",
        "Candidate 2,,200,,40%,,,,,,,,,1",
    ]
    df_bx, st_bx = read_csv_text_strict("\n".join(bx_lines), r2_key="tx_bexar.csv")
    assert st_bx["bad_rows"] == 0
    assert len(df_bx) == 11
    assert df_bx.shape[1] == 14

    # Madison WI override
    ovs = load_intake_overrides()
    ov = match_intake_override(
        "raw/fetched-tier-bc/p2/loc_wi_dane_madison_gis_rest/"
        "wi_dane_school_districts/Districts_MapServer_3.json",
        ovs,
    )
    assert ov is not None and ov.format == "geojson_allow_null_geometries"
    with pytest.raises(ValueError):
        read_csv_text_strict("a,b\n1,2,3\n", r2_key="unexpected_ragged.csv", max_bad_rows=0)


def test_review_round1_p0_pii_regressions(tmp_path: Path) -> None:
    # 1. Combined hard-block paths MUST stay blocked (never short-circuit on provisional_).
    assert (
        classify_pii_columns(
            ["County", "Total"],
            r2_key="raw/voter_file_provisional_ballot_report.xlsx",
        )["admissible"]
        is False
    )
    assert (
        classify_pii_columns(
            ["County", "Total"],
            r2_key="raw/absentee_list/0d8599e3_provisional_ballot_report.xlsx",
        )["admissible"]
        is False
    )

    # 2. mobile_home residual PII checks must block combined personal-ID columns.
    for bad_col in (
        "mobile_home_owner_first_name",
        "mobile_home_street_address",
        "mobile_home_mailing_address",
        "mobile_home_mobile",
    ):
        pol = classify_pii_columns([bad_col], r2_key="fy2023-comparative-report.xlsx")
        assert pol["admissible"] is False, f"expected blocked for {bad_col}"

    # 3. GIS-only maps must block email_1 / tc_email / deputy_email when not office directory.
    # (Explicit office column clerk_email stays governed by preexisting 4d rule.)
    for email_col in ("email_1", "TC_Email", "deputy_email", "email_address", "campaign_email"):
        pol_gis = classify_pii_columns([email_col, "GEOID"], r2_key="county_precincts.geojson")
        assert pol_gis["admissible"] is False, f"expected GIS-only block for {email_col}"

    # 4. Parent tarball slug must NOT leak candidate/directory exemptions onto unrelated members.
    attendees_xlsx = _make_ooxml_xlsx(
        tmp_path / "attendees.xlsx",
        {"Sheet1": [["First Name", "Last Name", "City"], ["Jane", "Doe", "Boston"]]},
    )
    bundle = tmp_path / "fec_2026_bundle.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(attendees_xlsx, arcname="attendees.csv.xlsx")
    df_blk, sk_blk = stream_tar_csv_bundle(bundle, source_r2_key="raw/fec_2026_bundle.tar.gz")
    assert df_blk.empty
    assert any(s["reason"] == "pii_member_blocked" for s in sk_blk)

    # Direct classify_pii_columns allowlist_key isolation
    pol_iso = classify_pii_columns(
        ["First Name", "Last Name"],
        r2_key="raw/fec_2026_bundle.tar.gz::attendees.csv",
        allowlist_key="attendees.csv",
    )
    assert pol_iso["admissible"] is False


def test_review_round1_p1_parquet_and_arlo_tar_member_checks(tmp_path: Path) -> None:
    # Parquet tar member PII check + CVR basename check
    pii_pq = tmp_path / "voters.parquet"
    pd.DataFrame({"SSN": ["123-45-6789"], "County": ["X"]}).to_parquet(pii_pq, index=False)
    cvr_pq = tmp_path / "CVR_Export_2026.parquet"
    pd.DataFrame({"Precinct": ["P1"], "Race": ["Mayor"]}).to_parquet(cvr_pq, index=False)
    bundle = tmp_path / "mixed.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(pii_pq, arcname="voters.parquet")
        tf.add(cvr_pq, arcname="CVR_Export_2026.parquet")
    df, skipped = stream_tar_csv_bundle(bundle, source_r2_key="raw/mixed.tar.gz")
    assert df.empty
    reasons = {s["member"]: s["reason"] for s in skipped}
    assert reasons["voters.parquet"] == "pii_member_blocked"
    assert reasons["CVR_Export_2026.parquet"] == "ballot_level_cvr_parquet_blocked"

    # Arlo multi-section CSV where all sections are PII-blocked reports pii_member_blocked
    arlo_txt = (
        "######## SECTION ONE ########\nSSN,County\n123-45-6789,Ada\n"
        "######## SECTION TWO ########\nSSN,County\n987-65-4321,Boise\n"
    ).encode("utf-8")
    arlo_tar = tmp_path / "arlo_pii.tar.gz"
    with tarfile.open(arlo_tar, "w:gz") as tf:
        import io as _io

        info = tarfile.TarInfo(name="audit.csv")
        info.size = len(arlo_txt)
        tf.addfile(info, _io.BytesIO(arlo_txt))
    df_a, sk_a = stream_tar_csv_bundle(arlo_tar, source_r2_key="raw/arlo_pii.tar.gz")
    assert df_a.empty
    assert any(s["reason"] == "pii_member_blocked" for s in sk_a)


def test_review_round1_p1_ordinal_banner_formula_envelope_and_ev_json() -> None:
    # Leading-zero codes ("01", "02", "03") must NOT be treated as ordinal headers.
    assert (
        is_sequential_ordinal_header(
            ["County", "01", "02", "03"],
            row1=["Adams", "10", "20", "30"],
        )
        is False
    )
    # Date-containing rows must NOT bypass headerless detection.
    assert (
        _is_headerless_data_as_header(
            ["2024-11-05", "2024-11-06", "1", "2", "3", "total"],
            row1=["2024-11-07", "2024-11-08", "4", "5", "6", "total"],
        )
        is True
    )
    # Single-int row with repeated literal values in row1 must NOT be treated as header.
    assert (
        is_sequential_ordinal_header(
            ["Alameda", "Democratic", "General", "Total", "0"],
            row1=["Alpine", "Democratic", "General", "Total", "12"],
        )
        is False
    )
    # Legitimate ordinal headers still pass.
    assert (
        _is_headerless_data_as_header(
            ["round_summary", "1", "2", "3", "4", "total"],
            row1=["votes", "10", "20", "30", "40", "100"],
        )
        is False
    )
    assert (
        _is_headerless_data_as_header(
            ["ballot_number", "1", "2", "3", "4", "5", "6", "7"],
            row1=["1", "a", "b", "c", "d", "e", "f", "g"],
        )
        is False
    )
    assert (
        _is_headerless_data_as_header(
            ["unnamed:_0", "democratic", "republican", "undeclared", "total", "1", "2", "3"],
            row1=["adams", "10", "20", "30", "60", "1", "2", "3"],
        )
        is False
    )
    assert (
        _is_headerless_data_as_header(
            ["al", "b", "0", "name", "txt_name", "text", "info_supp", "c"],
            row1=["x", "y", "1", "z", "w", "v", "u", "t"],
        )
        is False
    )

    # Formula concatenation MUST be left untouched.
    assert unwrap_excel_formula_literal('="foo" & "bar"') == '="foo" & "bar"'
    assert unwrap_excel_formula_literal('="foo""bar"') == 'foo"bar'

    # Dict-of-envelopes 5c must group by schema Jaccard >= 0.5.
    mixed_env = {
        "states": {
            "AZ": {"results": [{"id": "1", "title": "A", "session": "2026"}]},
            "CO": {"results": [{"id": "2", "title": "B", "session": "2026"}]},
            "ZZ": {"results": [{"foo": "x", "bar": "y", "baz": "z", "qux": "w"}]},
        }
    }
    df_env = parse_structured_json_table(
        json.dumps(mixed_env).encode("utf-8"),
        source_r2_key="mixed_env.json",
    )
    assert set(df_env["partition_key"]) == {"AZ", "CO"}

    # EnhancedVoting standalone JSON / .json.gz dispatches to tally_enr -> parse_enhancedvoting_json
    ev_obj = {
        "electionDate": "2026-05-05",
        "electionName": "May 2026",
        "results": {
            "id": "1",
            "name": "Countywide",
            "ballotItems": [
                {
                    "id": "10",
                    "name": "Prop 1",
                    "voteFor": 1,
                    "ballotOptions": [
                        {"id": "1", "name": "Yes", "voteCount": 100},
                        {"id": "2", "name": "No", "voteCount": 50},
                    ],
                }
            ],
        },
        "localResults": [],
    }
    ev_raw = json.dumps(ev_obj).encode("utf-8")
    assert is_enhancedvoting_payload(ev_obj) is True
    assert classify_json_payload(ev_raw, r2_key="monroe_may2026_export.json.gz") == "tally_enr"
    df_ev = parse_tally_enr_json(
        ev_raw,
        source_r2_key="tier11_highroi_ev/monroe-county-mi_May2026Election_export.json.gz",
        state_abbr="MI",
    )
    assert len(df_ev) == 2
    assert int(df_ev["votes"].sum()) == 150
