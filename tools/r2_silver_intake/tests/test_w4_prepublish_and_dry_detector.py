"""Regression tests for Wave 4 pre-publish fixes, signal rescues, and the 8-rule DRY detector."""

from __future__ import annotations

from collections import Counter
import gzip
import io
import json
from pathlib import Path
import zipfile

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import DEFAULT_RAW_BUCKET
from r2_silver_intake.cli._runner_common import (
    compact_census_cd_segments,
    duckdb_stream_csv_to_parquet,
    emit_census_cd_pl_zip_parquets,
)
from r2_silver_intake.cli.audit_silver_outputs import audit_silver_directory
from r2_silver_intake.cli.normalize_r2_chunked import (
    _CVR_SKIP_MEMBER_MARKERS,
    ChunkedArchive,
    ChunkPart,
    _member_looks_like_cvr,
    _process_mixed_archive_members,
)
from r2_silver_intake.cli.normalize_r2_silver import _effective_silver_route
from r2_silver_intake.cli.publish_silver_release import (
    _extract_receipt_lineage,
    _pick_family_readback_artifact,
    _verify_cluster_index_parquet,
)
from r2_silver_intake.common import _emit_receipt_v2, stamp_parquet_receipt
from r2_silver_intake.intake.adapters.archive_unpacker import census_segment_column_names
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_COLUMNS,
    _rows_from_counter,
    aggregate_cvr_delimited_lines,
    aggregate_cvr_zip_bytes,
    aggregate_dominion_json_cvr,
    aggregate_ess_xlsx_cvr,
    aggregate_nist_or_hart_xml,
    is_clearballot_sidecar_member,
    is_cvr_meta_column,
    is_dominion_long_header,
    is_dominion_manifest_or_config_key,
    is_non_cvr_summary_or_log_csv,
    is_non_cvr_summary_or_log_rows,
    load_dominion_manifest_bundle_from_mapping,
    sniff_cvr_vendor_and_delimiter,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
    finalize_enr_frame,
)
from r2_silver_intake.intake.adapters.tabular import (
    _looks_like_delimited_text_bytes,
    _normalize_excel_sheet_with_stats,
    classify_excel_sheet_role,
    detect_excel_header_row,
    detect_row0_header_inversion,
    is_placeholder_header,
    is_rla_audit_report,
    is_suspect_header_token,
    strip_rla_ballot_serial_cols,
)
from r2_silver_intake.intake.pii_policy import (
    PRIVATE_RESTRICTED_LICENSE,
    classify_pii_columns,
    has_individual_pii,
)
from r2_silver_intake.intake.writers import write_silver_parquet


def test_co_rla_no_data_banner_serial_strip_and_none_col_preservation() -> None:
    """'No Data'-padded CO RLA banners must resolve real headers and strip ballot serials."""
    raw_df = pd.DataFrame(
        [
            ["Custer County Summary Report", "No Data", "No Data", "No Data", "No Data"],
            ["Round 1", "No Data", "Number of Ballot Cards Audited: 23", "No Data", "No Data"],
            ["No Discrepancies Recorded", "No Data", "No Data", "No Data", "No Data"],
            ["Ballot Cards Selected", "", "", "", ""],
            ["Imprinted ID", "Audited", "Discrepancy", "Disagreement", "Ballot Type"],
            ["102-8-4", "Yes", "No", "No", "01"],
            ["102-8-5", "Yes", "No", "No", "01"],
        ]
    )
    assert detect_excel_header_row(raw_df) == 4
    df, receipt = _normalize_excel_sheet_with_stats(raw_df, sheet_name="Custer County")
    assert receipt.banner_rows == 4
    assert list(df.columns) == [
        "Imprinted ID",
        "Audited",
        "Discrepancy",
        "Disagreement",
        "Ballot Type",
    ]
    assert is_rla_audit_report(df.columns, source_name="stateCoordinatedAuditReport.xlsx") is True
    cleaned = strip_rla_ballot_serial_cols(df)
    assert "Imprinted ID" not in cleaned.columns
    assert list(cleaned.columns) == ["Audited", "Discrepancy", "Disagreement", "Ballot Type"]
    assert cleaned.iloc[0].to_dict()["Ballot Type"] == "01"

    # Keep populated 'None' columns while dropping empty 'No Data' and 'Unnamed:' columns.
    party_df = pd.DataFrame(
        [
            ["County", "None", "No Data", "Unnamed: 3"],
            ["Adams", "12", "No Data", ""],
            ["Arapahoe", "18", "", ""],
        ]
    )
    norm_party, _ = _normalize_excel_sheet_with_stats(party_df, sheet_name="Totals")
    assert list(norm_party.columns) == ["County", "None"]
    assert norm_party.iloc[1]["None"] == "18"


def test_ca_2008_uocava_doc_sheets_and_ri_3col_headerless_excel() -> None:
    """Cover tabs classify as doc_sheet and 3-non-empty-cell headerless sheets keep Row 0."""
    cover_df = pd.DataFrame(
        [
            ["Title", "Deputy Secretary of State"],
            ["Office", "California Secretary of State"],
            ["City", "Sacramento"],
        ]
    )
    example_df = pd.DataFrame(
        [
            ["Below is an example of completed entry for question A1:", "", "", ""],
            ["Local Jurisdiction", "", "Registered Voters", "Comments"],
            ["", "", "Enter number", "Explain Other"],
            ["Example County", "0699900000", "1234", ""],
        ]
    )
    county_df = pd.DataFrame(
        [
            ["Local Jurisdiction", "Jurisdiction ID", "B1a", "B1b"],
            ["Alameda County", "0600100000", "3217", "15"],
            ["Alpine County", "0600300000", "12", "0"],
        ]
    )
    assert classify_excel_sheet_role("Information Supplied By", cover_df) == "doc_sheet"
    assert classify_excel_sheet_role("Example", example_df) == "doc_sheet"
    assert classify_excel_sheet_role("B. UOCAVA", county_df) == "data"

    # RI Primary_24_Summary_EX.xlsx: 3 non-empty cells on Row 0 with repeated literal + numeric ID.
    ri_df = pd.DataFrame(
        [
            ["REGISTERED VOTERS - TOTAL", "Barrington 0101", "", "002242", "", ""],
            ["REGISTERED VOTERS - TOTAL", "Barrington 0102", "", "005305", "", ""],
            ["REGISTERED VOTERS - TOTAL", "Barrington 0104", "", "004016", "", ""],
        ]
    )
    ri_norm, ri_rec = _normalize_excel_sheet_with_stats(ri_df, sheet_name="Prim24SummaryEX")
    assert ri_rec.header_rows == 0
    assert list(ri_norm.columns) == ["col_0", "col_1", "col_2", "col_3", "col_4", "col_5"]
    assert len(ri_norm) == 3
    assert ri_norm.iloc[0]["col_1"] == "Barrington 0101"


def test_checksum_txt_exclusion_and_suspect_header_detectors() -> None:
    """SHA256SUMS*.txt and non-delimited logs fail delimited check and header detectors."""
    assert "sha256" in _CVR_SKIP_MEMBER_MARKERS
    assert "checksum" in _CVR_SKIP_MEMBER_MARKERS
    sha_txt = ("4f9c2d1e" * 8 + "  Adams.csv\n" + "a1b2c3d4" * 8 + "  Arapahoe.csv\n").encode(
        "utf-8"
    )
    assert _looks_like_delimited_text_bytes(sha_txt) is False
    assert is_suspect_header_token("4f9c2d1e" * 8 + "__adams.csv") is True
    assert is_suspect_header_token("# SHA256SUMS for corla") is True
    assert detect_row0_header_inversion(["no_data", "no_data_1", "custer_summary"]) is True


def test_census_segment_names_and_national_compaction(tmp_path: Path) -> None:
    """Official Census names map cleanly and compact_census_cd_segments conserves 100% rows."""
    geo_cols = census_segment_column_names(97, is_geo=True, segment_id="geo2020")
    assert (geo_cols[0], geo_cols[2], geo_cols[7]) == ("FILEID", "SUMLEV", "LOGRECNO")
    assert geo_cols[-4:] == ["INTPTLON", "LSADC", "PARTFLAG", "UGA"]
    seg1_cols = census_segment_column_names(81, is_geo=False, segment_id="seg01")
    assert seg1_cols[:6] == ["FILEID", "STUSAB", "CHARITER", "CIFSN", "LOGRECNO", "seg01_c005"]

    zips_root = tmp_path / "zips"
    zips_root.mkdir()
    stage1 = tmp_path / "stage_ca"
    stage2 = tmp_path / "stage_tx"
    for st, fips, stage, n in (("CA", "06", stage1, 3), ("TX", "48", stage2, 4)):
        zp = zips_root / f"{st.lower()}2020.cd19.zip"
        geo_lines: list[str] = []
        seg_lines: list[str] = []
        for r in range(1, n + 1):
            row = ["01" if c in (12, 14) else ("040" if c == 2 else str(c)) for c in range(97)]
            row[0] = "CD119"
            row[1] = st
            row[7] = f"{r:07d}"
            row[8] = f"1000000US{fips}{r:010d}"
            row[12] = fips
            row[14] = "001"
            row[64] = "01"
            row[77] = "000101"
            row[84] = str(r * 10)
            row[85] = "0"
            row[86] = f"Block {r}"
            row[87] = f"Block {r}"
            row[90] = str(r * 20)
            row[91] = str(r * 5)
            row[92] = "+30.0"
            row[93] = "-97.0"
            geo_lines.append("|".join(row))
            seg_lines.append(f"CD119|{st}|000|01|{r:07d}|{r * 100}|{r * 50}")
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr(f"{st.lower()}geo2020.cd19", "\n".join(geo_lines) + "\n")
            zf.writestr(f"{st.lower()}000012020.cd19", "\n".join(seg_lines) + "\n")
        emit_census_cd_pl_zip_parquets(
            zp,
            out_dir=stage / "silver" / "v1" / "tabular",
            file_prefix=f"arch_{st.lower()}_cd19",
            silver_dir_prefix="silver/v1/tabular",
            source_r2_key=f"raw/census/cd119/{st.lower()}2020.cd19.zip",
            source_sha256=(fips[0] * 64),
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/raw/census/cd119/{st.lower()}2020.cd19.zip"],
            raw_sha256={f"raw/census/cd119/{st.lower()}2020.cd19.zip": fips[0] * 64},
        )

    comp_dir = tmp_path / "compacted" / "silver" / "v1" / "tabular"
    rep = compact_census_cd_segments([stage1, stage2], comp_dir)
    assert rep["compacted_groups"] == 2
    assert rep["total_input_shards"] == 4
    assert rep["total_input_rows"] == rep["total_output_rows"] == 14
    seg_pq = comp_dir / "census_2020_cd119__seg00001.parquet"
    assert seg_pq.is_file()
    con = duckdb.connect(":memory:")
    rows = con.execute(
        f"SELECT STUSAB, COUNT(*), SUM(CAST(seg01_c005 AS BIGINT)) "
        f"FROM read_parquet('{seg_pq}') GROUP BY STUSAB ORDER BY STUSAB"
    ).fetchall()
    con.close()
    assert rows == [("CA", 3, 600), ("TX", 4, 1000)]


def test_cvr_hygiene_denton_long_clearballot_and_camden_manifests() -> None:
    """Verify Hart/CSV newline scrubbing, ClearBallot sidecars, Denton TX, and Camden JSON."""
    # 1. Meta columns include new leakage fields.
    for col in ("Results Report", "Original Ballot Exception", "Style", "PartyID", "PrecinctName"):
        assert is_cvr_meta_column(col) is True

    # 2. Hart XML newline scrubbing in contest/selection names.
    hart_xml = (
        b"<Cvr><Precinct>P1</Precinct><BallotType>Mail</BallotType>"
        b"<Contest><Name>Mayor\nCity of Austin</Name>"
        b"<Option><Name>Jane\r\nDoe</Name><Value>1</Value></Option></Contest></Cvr>"
    )
    hart_df = aggregate_nist_or_hart_xml(hart_xml, source_r2_key="raw/tx/hart.xml")
    assert len(hart_df) == 1
    assert "\n" not in hart_df.iloc[0]["contest_name"]
    assert hart_df.iloc[0]["contest_name"] == "Mayor City of Austin"

    # 3. ClearBallot sidecars & Dominion manifests classification.
    assert is_clearballot_sidecar_member("or/Wasco.parties.csv.gz") is True
    assert is_clearballot_sidecar_member("wi/Sheboygan.precincts_1_.csv.gz") is True
    assert is_clearballot_sidecar_member("or/Josephine/Contests.csv") is True
    assert is_clearballot_sidecar_member("tx/Denton__CVR_-_President.csv.gz") is False
    assert is_dominion_manifest_or_config_key("nj/pre2024__camden__CandidateManifest.json.gz")
    assert is_dominion_manifest_or_config_key("graph/ca-graph-manifest.json") is False
    camden_rk = "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/pre2024__camden__CvrExport.json.gz"
    assert _effective_silver_route({"r2_key": camden_rk, "route": "json_enr"}) == "cvr_canonical"

    # ClearBallot ZIP skips Parties.csv while retaining actual CVR rows.
    cb_buf = io.BytesIO()
    with zipfile.ZipFile(cb_buf, "w") as zf:
        zf.writestr("Parties.csv", "PartyID,PartyName\n1,Democratic\n")
        zf.writestr(
            "cvr.csv",
            "RowNumber,BoxID,BallotType,Precinct,Choice_1_1:President:Alice\n"
            "1,10,Mail,Pct 1,1\n2,10,Mail,Pct 1,1\n",
        )
    cb_df = aggregate_cvr_zip_bytes(
        cb_buf.getvalue(),
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/or/Josephine.zip",
        vendor_format="clearballot_csv",
    )
    assert set(cb_df["contest_name"]) == {"President"}
    assert int(cb_df["votes"].sum()) == 2

    # 4. Scanner hardware (Clinton OH) and batch manifest (Orange CA) rejected as non-CVR.
    assert is_non_cvr_summary_or_log_rows(
        [
            [
                "Scanner Serial",
                "Scan Station",
                "Scanner Model",
                "# Precinct Styles",
                "%",
                "Unreadable",
            ]
        ]
    )
    assert is_non_cvr_summary_or_log_rows([["Batch Name", "Number of Ballots", "Container"]])

    # 5. Denton TX tidy long-format CSV rescues (Race, Candidate) vs DeviceSerial.
    denton_lines = [
        "cid,Precinct,DeviceType,DeviceSerial,VotingType,Race,Candidate\n",
        "1,2018 - 049,Scan,1700982807,Early Voting,President/Vice President,Joseph R. Biden\n",
        "2,2018 - 049,Scan,1700982807,Early Voting,President/Vice President,Joseph R. Biden\n",
        "3,2018 - 049,Scan,1700982807,Election Day,US Senator,John Cornyn\n",
    ]
    vfmt, _ = sniff_cvr_vendor_and_delimiter(denton_lines)
    assert vfmt == "dominion_long_csv"
    denton_df = aggregate_cvr_delimited_lines(
        denton_lines,
        source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/Denton__CVRs_-_Denton.zip",
    )
    assert int(denton_df["votes"].sum()) == 3
    assert set(denton_df["contest_name"]) == {"President/Vice President", "US Senator"}
    assert set(denton_df["ballot_type"]) == {"Early Voting", "Election Day"}
    assert "DeviceSerial" not in set(denton_df["contest_name"])
    # Negative check: pre-aggregated ENR/summary table with Votes column is NOT long-format CVR.
    assert is_dominion_long_header(["Precinct", "Race", "Candidate", "Votes"]) is False

    # 6. Camden sibling .json.gz manifest loader resolves numeric Dominion JSON IDs.
    manifest_map = {
        "nj/pre2024__camden__ContestManifest.json.gz": gzip.compress(
            json.dumps(
                {"List": [{"Id": 10, "Description": "President of the United States"}]}
            ).encode()
        ),
        "nj/pre2024__camden__CandidateManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 101, "Description": "Joseph R. Biden"}]}).encode()
        ),
        "nj/pre2024__camden__PrecinctPortionManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 5, "Description": "Camden Ward 1 Pct 2"}]}).encode()
        ),
        "nj/pre2024__camden__CountingGroupManifest.json.gz": gzip.compress(
            json.dumps({"List": [{"Id": 1, "Description": "Vote By Mail"}]}).encode()
        ),
        "nj/pre2024__camden__ElectionEventManifest.json.gz": gzip.compress(
            json.dumps(
                {
                    "List": [
                        {
                            "ElectionDate": "2020-11-03T00:00:00",
                            "Jurisdiction": "Camden County, NJ",
                        }
                    ]
                }
            ).encode()
        ),
    }
    (c_map, cand_map, p_map, cg_map), (ev_label, ev_jur) = (
        load_dominion_manifest_bundle_from_mapping(manifest_map)
    )
    assert (ev_label, ev_jur) == ("2020", "Camden County, NJ")
    cvr_json = {
        "Sessions": [
            {
                "CountingGroupId": 1,
                "Original": {
                    "PrecinctPortionId": 5,
                    "Contests": [{"Id": 10, "Marks": [{"CandidateId": 101, "IsVote": True}]}],
                },
            }
        ]
    }
    camden_df = aggregate_dominion_json_cvr(
        cvr_json,
        source_r2_key=camden_rk,
        jurisdiction_name=ev_jur,
        election_label=ev_label,
        contest_lookup=c_map,
        candidate_lookup=cand_map,
        precinct_lookup=p_map,
        counting_group_lookup=cg_map,
    )
    assert len(camden_df) == 1
    row0 = camden_df.iloc[0]
    assert row0["contest_name"] == "President of the United States"
    assert row0["selection_name"] == "Joseph R. Biden"
    assert row0["precinct_name"] == "Camden Ward 1 Pct 2"
    assert row0["ballot_type"] == "Vote By Mail"


def test_enr_blank_choice_and_pii_precision() -> None:
    """ENR drops 0-vote blank choices, tags >0-vote blank choices, and PII avoids WI clerks FP."""
    enr_rows = [
        {
            "source_r2_key": "raw/ut/ut.json",
            "jurisdiction_name": "UT",
            "contest_name": "Mayor",
            "choice_name": "",
            "votes": 0,
        },
        {
            "source_r2_key": "raw/ut/ut.json",
            "jurisdiction_name": "UT",
            "contest_name": "Mayor",
            "choice_name": "",
            "votes": 42,
        },
        {
            "source_r2_key": "raw/ut/ut.json",
            "jurisdiction_name": "UT",
            "contest_name": "Mayor",
            "choice_name": "Alice",
            "votes": 100,
        },
    ]
    df = finalize_enr_frame(enr_rows)
    assert list(df.columns) == list(ELECTION_RESULTS_COLUMNS)
    assert len(df) == 2
    assert set(df["choice_name"]) == {"(unspecified choice)", "Alice"}

    clerks_res = has_individual_pii(
        ["county", "clerk", "name", "phone1", "phone2", "email"],
        r2_key="raw/wi/WI_2026_county_municipal_clerks.xlsx",
        entity_grain="voter_aggregate",
    )
    assert clerks_res["has_pii"] is False

    roster_res = has_individual_pii(
        ["vuid", "state_voter_id", "name", "phone1"],
        r2_key="raw/tx/voter_roll.csv",
        entity_grain="voter_aggregate",
    )
    assert roster_res["has_pii"] is True
    assert set(roster_res["pii_columns"]) >= {"vuid", "state_voter_id", "name", "phone1"}


def _write_stamped_pq(
    path: Path,
    df: pd.DataFrame,
    *,
    source_url: str,
    bypass_pii_stamp_for_audit_test: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    raw_key = source_url.split(f"r2://{DEFAULT_RAW_BUCKET}/", 1)[-1]
    if bypass_pii_stamp_for_audit_test:
        _emit_receipt_v2(
            path,
            source_urls=[source_url],
            entity_grain="voter_aggregate",
            tier="C",
            raw_sha256={raw_key: "a" * 64},
            extra_meta=None,
            visibility="public",
            parser_version="test@1.0.0",
            adapter_id="test",
            conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
            silver_r2_key=None,
            enclave_classification=None,
        )
    else:
        stamp_parquet_receipt(
            path,
            source_urls=[source_url],
            entity_grain="voter_aggregate",
            raw_sha256={raw_key: "a" * 64},
            parser_version="test@1.0.0",
            adapter_id="test",
            conservation={"raw_rows": len(df), "silver_rows": len(df), "bad_rows": 0},
        )


def test_dry_universal_detector_all_8_rules(tmp_path: Path) -> None:
    """All 8 INVARIANT_SPECS fire cleanly on synthetic faults and pass on valid Silver trees."""
    bad_root = tmp_path / "bad_silver" / "v1"
    # Rule 1 (PII column leak), Rule 2 (No Data banner + empty col), Rule 8 (empty-string masking).
    _write_stamped_pq(
        bad_root / "tabular" / "bad_tab.parquet",
        pd.DataFrame(
            {
                "vuid": ["123456"],
                "no_data": ["val"],
                "no_data_1": [""],
                "source_r2_key": ["raw/x/bad_tab.csv"],
            }
        ),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/x/bad_tab.csv",
        bypass_pii_stamp_for_audit_test=True,
    )
    # Rule 3 & Rule 6 (CVR meta contest, newline contest, wrong state).
    write_silver_parquet(
        pd.DataFrame(
            [
                {
                    "vendor_format": "ess_cvr_csv",
                    "source_r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/x.csv.gz",
                    "source_sha256": "b" * 64,
                    "source_trust": "unverified_third_party_mirror",
                    "reconciled_vs_official": False,
                    "jurisdiction_name": "WI",
                    "election_label": "2020",
                    "precinct_name": "P1",
                    "ballot_type": "Mail",
                    "contest_name": "Results\nReport",
                    "selection_name": "N",
                    "party": "",
                    "is_overvote": False,
                    "is_undervote": False,
                    "is_writein": False,
                    "votes": 5,
                }
            ]
        ),
        bad_root / "cvr_canonical" / "bad_cvr.parquet",
        expected_columns=[
            "vendor_format",
            "source_r2_key",
            "source_sha256",
            "source_trust",
            "reconciled_vs_official",
            "jurisdiction_name",
            "election_label",
            "precinct_name",
            "ballot_type",
            "contest_name",
            "selection_name",
            "party",
            "is_overvote",
            "is_undervote",
            "is_writein",
            "votes",
        ],
        source_urls=[
            f"r2://{DEFAULT_RAW_BUCKET}/raw/fetched-tier-bc/votedatabase_cvr_mirror/mi/x.csv.gz"
        ],
        adapter_id="cvr_canonical",
    )
    # Rule 4 (multi-row JSON blob) & Rule 7 (duplicate raw-sha cluster)
    blob_payload = json.dumps({"races": ["x" * 11_000]})
    blob_df = pd.DataFrame(
        {
            "id": ["1", "2"],
            "payload": [blob_payload, blob_payload],
            "source_r2_key": ["raw/x/blob.json", "raw/x/blob.json"],
        }
    )
    _write_stamped_pq(
        bad_root / "tabular" / "blob_a.parquet",
        blob_df,
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/x/blob.json",
    )
    _write_stamped_pq(
        bad_root / "tabular" / "blob_b.parquet",
        blob_df,
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/x/blob.json",
    )
    # Rule 5 (unannotated truncation cliff) & Rule 8 (derived asserted != False) & quarantine leak
    _write_stamped_pq(
        bad_root / "tabular" / "cliff_tab.parquet",
        pd.DataFrame(
            {
                "county": [f"County {i}" for i in range(1_000)],
                "source_r2_key": [
                    "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz"
                ]
                * 1_000,
            }
        ),
        source_url=(
            f"r2://{DEFAULT_RAW_BUCKET}/"
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz"
        ),
    )
    _write_stamped_pq(
        bad_root / "derived" / "bad_derived.parquet",
        pd.DataFrame({"county_fips": ["06001"], "metric": [1.0]}),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/x/derived_other.csv",
    )
    rec_der = bad_root / "derived" / "bad_derived.parquet.sha256.json"
    der_payload = json.loads(rec_der.read_text(encoding="utf-8"))
    der_payload["asserted"] = True
    rec_der.write_text(json.dumps(der_payload), encoding="utf-8")

    audit_bad = audit_silver_directory(bad_root, require_receipts=True, workers=2)
    assert audit_bad["verdict"] == "FAIL"
    p0_gates = {f["gate"] for f in audit_bad["p0_failures"]}
    p1_gates = {w["gate"] for w in audit_bad["p1_warnings"]}
    assert {
        "pii_column_gate",
        "tabular_banner_or_checksum_header",
        "mislabel_or_manual_quarantine_leak",
        "cvr_meta_contest_leak",
        "cvr_newline_in_contest_name",
        "cvr_cross_state_misattribution",
        "derived_asserted_must_be_false",
    } <= p0_gates
    assert {
        "tabular_multirow_json_blob",
        "duplicate_raw_sha_cluster",
        "receipt_unannotated_truncation_cliff",
        "tabular_empty_string_null_masking",
    } <= p1_gates

    # Clean directory must pass with 0 P0 failures and 0 P1 warnings.
    clean_root = tmp_path / "clean_silver" / "v1"
    _write_stamped_pq(
        clean_root / "tabular" / "clean_tab.parquet",
        pd.DataFrame(
            {
                "county_fips": ["06001", "06003"],
                "registered_voters": [1000, None],
                "source_r2_key": ["raw/ca/reg.csv", "raw/ca/reg.csv"],
            }
        ),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/ca/reg.csv",
    )
    audit_ok = audit_silver_directory(clean_root, require_receipts=True, workers=2)
    assert audit_ok["verdict"] == "PASS"
    assert audit_ok["p0_failures"] == []
    assert audit_ok["p1_warnings"] == []


def test_publish_lineage_cluster_index_and_readback_selection(tmp_path: Path) -> None:
    """Publish helpers extract full lineage, verify cluster indexes, and prefer new uploads."""
    pq_path = tmp_path / "silver" / "v1" / "tabular" / "clean.parquet"
    _write_stamped_pq(
        pq_path,
        pd.DataFrame({"county_fips": ["06001"], "votes": [10]}),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/ca/k1.csv",
    )
    lin = _extract_receipt_lineage(pq_path)
    assert lin["adapter_id"] == "test"
    assert lin["parser_version"] == "test@1.0.0"
    assert lin["raw_r2_key_count"] == 1
    assert lin["raw_r2_keys"] == ["raw/ca/k1.csv"]

    idx_pq = tmp_path / "_tabular_cluster_index.parquet"
    idx_df = pd.DataFrame(
        [
            {
                "silver_r2_key": "silver/v1/tabular/a.parquet",
                "family": "tabular",
                "source_group": "a",
                "header_sig": "h1",
                "source_file_count": 1,
                "row_count": 5,
                "col_count": 2,
                "subtotals_dropped": 0,
                "parquet_bytes": 1024,
                "parquet_sha256": "a" * 64,
                "columns_json": '["county_fips","votes"]',
                "source_r2_keys_json": '["raw/ca/k1.csv"]',
            }
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(
            idx_df,
            schema=pa.schema(
                [
                    ("silver_r2_key", pa.string()),
                    ("family", pa.string()),
                    ("source_group", pa.string()),
                    ("header_sig", pa.string()),
                    ("source_file_count", pa.int64()),
                    ("row_count", pa.int64()),
                    ("col_count", pa.int64()),
                    ("subtotals_dropped", pa.int64()),
                    ("parquet_bytes", pa.int64()),
                    ("parquet_sha256", pa.string()),
                    ("columns_json", pa.string()),
                    ("source_r2_keys_json", pa.string()),
                ]
            ),
            preserve_index=False,
        ),
        idx_pq,
    )
    _verify_cluster_index_parquet(idx_pq, family="tabular")

    dup_idx = pd.concat([idx_df, idx_df], ignore_index=True)
    dup_idx_pq = tmp_path / "_bad_cluster_index.parquet"
    pq.write_table(pa.Table.from_pandas(dup_idx, preserve_index=False), dup_idx_pq)
    with pytest.raises(ValueError, match="blank or duplicate"):
        _verify_cluster_index_parquet(dup_idx_pq, family="tabular")

    picked = _pick_family_readback_artifact(
        [
            {"silver_r2_key": "silver/v1/tabular/old.parquet"},
            {"silver_r2_key": "silver/v1/tabular/new.parquet"},
        ],
        newly_uploaded_keys={"silver/v1/tabular/new.parquet"},
    )
    assert picked is not None and picked["silver_r2_key"] == "silver/v1/tabular/new.parquet"


def test_blind_review_regression_fixes(tmp_path: Path) -> None:
    """Verify all 5 blocking defects and key non-blocking fixes from blind review."""
    # 1a. Unsanitized drop_cols & public_facility contact names must fail has_individual_pii.
    assert has_individual_pii(["county", "user_ip"], r2_key="raw/ca/reg.csv")["has_pii"] is True
    assert (
        has_individual_pii(
            ["county", "ip_address", "created_user", "modified_by", "editor"],
            r2_key="raw/ca/reg.csv",
        )["has_pii"]
        is True
    )
    assert (
        has_individual_pii(
            ["county", "user_ip", "created_user"],
            r2_key="raw/ca/precincts.geojson",
            entity_grain="public_facility",
        )["has_pii"]
        is True
    )
    assert (
        has_individual_pii(
            ["county", "poc_name", "contact_name"],
            r2_key="raw/ca/polling.geojson",
            entity_grain="public_facility",
        )["has_pii"]
        is True
    )
    assert (
        has_individual_pii(
            ["county", "facility_name", "facility_address"],
            r2_key="raw/ca/polling.geojson",
            entity_grain="public_facility",
        )["has_pii"]
        is False
    )

    # 1b/1c. Quarantine & PRIVATE_RESTRICTED_LICENSE caught via receipt_keys without source_r2_key.
    sc_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(
        [
            {
                "r2_key": "raw/restricted/secret_roll.csv",
                "license_class": PRIVATE_RESTRICTED_LICENSE,
                "declared_ext": ".csv",
                "detected_format": "csv",
            },
            {
                "r2_key": "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz",
                "license_class": "open_academic_civic",
                "declared_ext": ".gz",
                "detected_format": "json",
            },
        ]
    ).to_parquet(sc_path, index=False)

    rec_only_root = tmp_path / "rec_only" / "v1"
    _write_stamped_pq(
        rec_only_root / "tabular" / "no_src_col.parquet",
        pd.DataFrame({"county": ["Otero"], "total": [10]}),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/restricted/secret_roll.csv",
    )
    ns_rec_p = rec_only_root / "tabular" / "no_src_col.parquet.sha256.json"
    ns_rec = json.loads(ns_rec_p.read_text(encoding="utf-8"))
    ns_rec["raw_sha256"][
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nm/Otero__CvrExport.json.gz"
    ] = "e" * 64
    ns_rec_p.write_text(json.dumps(ns_rec), encoding="utf-8")

    _write_stamped_pq(
        rec_only_root / "tabular" / "multi_cluster.parquet",
        pd.DataFrame({"county": ["Madison"], "clerk_office_label": ["Alice"], "total": [5]}),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/wi/clerks.xlsx",
    )
    # Append hard-blocked 2nd source into multi_cluster receipt while key[0] is benign clerk path.
    mc_rec_p = rec_only_root / "tabular" / "multi_cluster.parquet.sha256.json"
    mc_rec = json.loads(mc_rec_p.read_text(encoding="utf-8"))
    mc_rec["raw_sha256"]["raw/tx/voter_file_2024.csv"] = "b" * 64
    mc_rec["source_urls"].append(f"r2://{DEFAULT_RAW_BUCKET}/raw/tx/voter_file_2024.csv")
    mc_rec_p.write_text(json.dumps(mc_rec), encoding="utf-8")

    # 5. ENR blank choice_name with votes > 0 fails enr_blank_choice_name.
    enr_df = pd.DataFrame(
        [
            {
                col: (
                    42
                    if col == "votes"
                    else (
                        False
                        if col in ("is_summary", "is_virtual_precinct")
                        else (
                            ""
                            if col == "choice_name"
                            else ("raw/ut/ut.json" if col == "source_r2_key" else "x")
                        )
                    )
                )
                for col in ELECTION_RESULTS_COLUMNS
            }
        ]
    )
    write_silver_parquet(
        enr_df,
        rec_only_root / "enr" / "bad_enr.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/raw/ut/ut.json"],
        adapter_id="enr",
    )

    rec_audit = audit_silver_directory(
        rec_only_root, schema_catalog_path=sc_path, require_receipts=True, workers=2
    )
    assert rec_audit["verdict"] == "FAIL"
    p0_gates = {f["gate"] for f in rec_audit["p0_failures"]}
    assert {
        "private_restricted_license_leak",
        "mislabel_or_manual_quarantine_leak",
        "pii_column_gate",
        "enr_blank_choice_name",
    } <= p0_gates

    # 2. Census compaction widens mixed BIGINT + DOUBLE shards losslessly via union_by_name=true.
    c_stage1 = tmp_path / "c_ca" / "silver" / "v1" / "tabular"
    c_stage2 = tmp_path / "c_tx" / "silver" / "v1" / "tabular"
    c_stage1.mkdir(parents=True)
    c_stage2.mkdir(parents=True)
    ca_seg = pd.DataFrame(
        {
            "FILEID": ["CD119"],
            "STUSAB": ["CA"],
            "CHARITER": ["000"],
            "CIFSN": ["01"],
            "LOGRECNO": ["0000001"],
            "seg01_c005": pd.Series([100], dtype="int64"),
        }
    )
    tx_seg = pd.DataFrame(
        {
            "FILEID": ["CD119"],
            "STUSAB": ["TX"],
            "CHARITER": ["000"],
            "CIFSN": ["01"],
            "LOGRECNO": ["0000001"],
            "seg01_c005": pd.Series([38.4], dtype="float64"),
        }
    )
    for pq_p, frame, st in (
        (c_stage1 / "ca_cd19__seg00001.parquet", ca_seg, "ca"),
        (c_stage2 / "tx_cd19__seg00001.parquet", tx_seg, "tx"),
    ):
        frame.to_parquet(pq_p, index=False)
        stamp_parquet_receipt(
            pq_p,
            source_urls=[f"r2://{DEFAULT_RAW_BUCKET}/raw/census/{st}.zip"],
            entity_grain="voter_aggregate",
            raw_sha256={f"raw/census/{st}.zip": "c" * 64},
            adapter_id="census_cd_pl_zip",
            extra_meta={
                "archive_kind": "census_cd_pl_zip",
                "congress_vintage": "cd119",
                "segment_id": "seg00001",
                "is_geo": False,
            },
        )
    comp_out = tmp_path / "comp_wide"
    compact_census_cd_segments([c_stage1.parents[2], c_stage2.parents[2]], comp_out)
    wide_df = pd.read_parquet(comp_out / "census_2020_cd119__seg00001.parquet")
    assert sorted(wide_df["seg01_c005"].tolist()) == pytest.approx([38.4, 100.0])

    # 3. "None" and "N/A" in real headers must not skip Row 0 or trigger audit banner failure.
    none_df = pd.DataFrame(
        [
            ["County", "Party", "Status", "None", "N/A"],
            ["Adams", "Democratic", "Active", "No Party", "Other"],
            ["Arapahoe", "Republican", "Inactive", "Unaffiliated", "Unknown"],
        ]
    )
    assert detect_excel_header_row(none_df) == 0
    assert is_placeholder_header("None") is False
    assert is_placeholder_header("N/A") is False
    assert (
        detect_row0_header_inversion(["County", "None", "N/A"], ["Adams", "Unaff", "Other"])
        is False
    )

    none_clean_root = tmp_path / "none_clean" / "v1"
    _write_stamped_pq(
        none_clean_root / "excel" / "party_none.parquet",
        pd.DataFrame({"County": ["Adams"], "None": ["12"], "source_r2_key": ["raw/co/t.xlsx"]}),
        source_url=f"r2://{DEFAULT_RAW_BUCKET}/raw/co/t.xlsx",
    )
    none_audit = audit_silver_directory(none_clean_root, require_receipts=True, workers=2)
    assert none_audit["verdict"] == "PASS"
    assert none_audit["p1_warnings"] == []

    # 4. CO RLA CSV with Imprinted ID classifies as non-CVR (_member_looks_like_cvr == False).
    rla_csv = (
        "Imprinted ID,Discrepancy,Consensus,Time of Submission,Ballot Type\n"
        "102-8-4,No,Yes,2026-11-10,01\n"
    )
    assert _member_looks_like_cvr("custer.csv", rla_csv) is False

    # Nits: ClearBallot sidecar regex preserves 2020_CVR_All_Contests.csv, magic-byte manifest load,
    # and _rows_from_counter sums newline variants without duplicate rows.
    assert is_clearballot_sidecar_member("2020_CVR_All_Contests.csv") is False
    (uncomp_lookups, _) = load_dominion_manifest_bundle_from_mapping(
        {
            "nj/pre2024__camden__CandidateManifest.json.gz": json.dumps(
                {"List": [{"Id": 7, "Description": "Alice"}]}
            ).encode()
        }
    )
    assert uncomp_lookups[1] == {"7": "Alice"}

    c_counts: Counter[tuple[str, str, str, str, str, bool, bool, bool]] = Counter(
        {
            ("P1", "Mail", "Mayor\nAustin", "Bob", "", False, False, False): 2,
            ("P1", "Mail", "Mayor Austin", "Bob", "", False, False, False): 3,
        }
    )
    summed = _rows_from_counter(
        c_counts,
        vendor_format="hart_verity_xml",
        source_r2_key="raw/tx/h.xml",
        source_sha256="d" * 64,
        source_trust="official_or_primary",
        jurisdiction_name="Travis, TX",
        election_label="2020",
    )
    assert len(summed) == 1
    assert int(summed.iloc[0]["votes"]) == 5
    assert summed.iloc[0]["contest_name"] == "Mayor Austin"


def test_mercer_nj_provisional_fed_cvr_exempt_while_voter_lists_stay_blocked() -> None:
    """Aggregated NJ mirror CVR exports with Provisional_FED in filename pass when PII-clean."""
    mercer_key = (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/"
        "pre2024__mercer__2022__Mercer_County_NJ_2022_Gen_CVR_Export_20221130161808_-_"
        "Mercer_Nov_GEN_Mail-In_Early_Voting_Provisional_FED.csv.gz"
    )
    ok_res = classify_pii_columns(list(CVR_CANONICAL_COLUMNS), r2_key=mercer_key)
    assert ok_res["admissible"] is True
    assert ok_res["real_pii_cols"] == []

    # Negative: CVR_Export + Provisional_FED containing voter PII must stay blocked.
    bad_cols = list(CVR_CANONICAL_COLUMNS) + ["voter_name"]
    bad_pii_res = classify_pii_columns(bad_cols, r2_key=mercer_key)
    assert bad_pii_res["admissible"] is False
    assert "blocked_path:provisional_" in bad_pii_res["reason"]

    # Negative: non-CVR provisional voter list remains blocked.
    bad_list = classify_pii_columns(
        ["county", "precinct", "status"],
        r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/nj/provisional_voter_list.csv.gz",
    )
    assert bad_list["admissible"] is False
    assert "blocked_path:provisional_" in bad_list["reason"]

    # Negative: NC non-mirror provisional path stays strictly blocked.
    bad_nc = classify_pii_columns(["county", "votes"], r2_key="raw/nc/provisional_2024.csv")
    assert bad_nc["admissible"] is False
    assert "blocked_path:provisional_" in bad_nc["reason"]


def test_nealmcb_co_rla_routing_serial_strip_and_xlsx_cvr_rejection(tmp_path: Path) -> None:
    """CO RLA comparison CSVs and No-Data summary workbooks route to tabular and reject CVR."""
    # 1. CO RLA CSV with consensus/storage_location/audit_board_comment/audit_reason.
    rla_cols = [
        "county_name",
        "contest_name",
        "storage_location",
        "audit_board_comment",
        "audit_reason",
        "consensus",
        "audited",
        "imprinted_id",
        "votes",
    ]
    assert is_rla_audit_report(rla_cols, source_name="co/2022/rla_comparison.csv") is True
    rla_csv_txt = (
        ",".join(rla_cols)
        + "\n"
        + "Adams,Governor,box 1,Clear mark,STATE_WIDE_CONTEST,YES,Yes,102-1-1,1\n"
    )
    assert _member_looks_like_cvr("co/2022/rla_cvr_comparison.csv", rla_csv_txt) is False

    # Check CVR meta column & regex coverage for RLA headers.
    for tok in (
        "contest_name",
        "storage_location",
        "audit_board_comment",
        "audit_reason",
        "audit_random_seed",
        "county_name",
        "record_type",
        "consensus",
        "audited",
    ):
        assert is_cvr_meta_column(tok) is True

    # 2. duckdb_stream_csv_to_parquet strips imprinted_id on RLA CSVs while blocking cvr_number.
    rla_path = tmp_path / "co_rla.csv"
    rla_path.write_text(rla_csv_txt, encoding="utf-8")
    rla_pq = tmp_path / "co_rla.parquet"
    res = duckdb_stream_csv_to_parquet(
        rla_path,
        rla_pq,
        source_r2_key="raw/nealmcb_auditcenter_repo.zip",
        source_sha256="e" * 64,
        source_member="2022/rla_comparison.csv",
        visibility="public",
    )
    assert res.silver_rows == 1
    out_cols = pq.read_schema(rla_pq).names
    assert "imprinted_id" not in out_cols
    assert "storage_location" in out_cols

    bad_cvr_path = tmp_path / "co_rla_bad_cvr.csv"
    bad_cvr_path.write_text(
        "county_name,contest_name,storage_location,consensus,cvr_number,votes\n"
        "Adams,Gov,box1,YES,999,1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="cvr_ballot_level_blocked"):
        duckdb_stream_csv_to_parquet(
            bad_cvr_path,
            tmp_path / "bad.parquet",
            source_r2_key="raw/nealmcb_auditcenter_repo.zip",
            source_sha256="e" * 64,
            source_member="2022/rla_bad.csv",
            visibility="public",
        )

    # 3. No-Data-padded CO RLA workbook with Audit Random Seed + County Summary Report rejects CVR.
    assert is_non_cvr_summary_or_log_rows(
        [
            ["No Data", "No Data", "No Data"],
            ["No Data", "No Data", "No Data"],
            ["No Data", "No Data", "No Data"],
            ["No Data", "No Data", "No Data"],
            ["Audit Random Seed", "92076602804272786701", ""],
            ["Rio Grande County Summary Report", "Round 1", ""],
            ["contest_name", "choice", "consensus"],
        ]
    )

    rla_wb = tmp_path / "co_rla_cvr_summary.xlsx"
    with pd.ExcelWriter(rla_wb, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["No Data", "No Data", "No Data", "No Data"],
                ["No Data", "No Data", "No Data", "No Data"],
                ["No Data", "No Data", "No Data", "No Data"],
                ["Audit Random Seed", "92076602804272786701", "", ""],
                ["Rio Grande County Summary Report", "Round 1", "", ""],
                ["county_name", "contest_name", "record_type", "consensus"],
                ["Rio Grande", "Governor", "UPLOADED", "YES"],
            ]
        ).to_excel(writer, sheet_name="Summary", index=False, header=False)
    rla_cdf = aggregate_ess_xlsx_cvr(rla_wb, source_r2_key="raw/nealmcb.zip")
    assert rla_cdf.empty

    # Positive control: genuine Dominion 4/5-row .xlsx still aggregates normally.
    dom_wb = tmp_path / "genuine_dom.xlsx"
    with pd.ExcelWriter(dom_wb, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["5.10.1.1", "", "", "", ""],
                ["", "", "", "Governor (Vote For=1)", "Governor (Vote For=1)"],
                ["", "", "", "Alice", "Bob"],
                ["", "", "", "DEM", "REP"],
                ["CvrNumber", "PrecinctPortion", "BallotType", "", ""],
                ["1", "Pct 1", "Mail", "1", "0"],
                ["2", "Pct 1", "Mail", "0", "1"],
            ]
        ).to_excel(writer, sheet_name="CVR", index=False, header=False)
    dom_cdf = aggregate_ess_xlsx_cvr(dom_wb, source_r2_key="raw/co/genuine_dom.xlsx")
    assert not dom_cdf.empty
    assert set(dom_cdf["vendor_format"]) == {"dominion_xlsx_4row"}
    assert int(dom_cdf["votes"].sum()) == 2

    # 4. CamelCase & duplicate RLA serial stripping + non-RLA imprintedid block in duckdb_stream.
    camel_csv = tmp_path / "camel_rla.csv"
    camel_csv.write_text(
        "CountyName,ContestName,StorageLocation,AuditBoardComment,AuditReason,"
        "Consensus,ImprintedId,ImprintedId,ScannerID,DbId,Votes\n"
        "Adams,Gov,box1,ok,STATE_WIDE,YES,102-1,102-2,55,9,1\n",
        encoding="utf-8",
    )
    camel_pq = tmp_path / "camel_rla.parquet"
    camel_res = duckdb_stream_csv_to_parquet(
        camel_csv,
        camel_pq,
        source_r2_key="raw/nealmcb_auditcenter_repo.zip",
        source_sha256="e" * 64,
        source_member="2022/camel_rla.csv",
        visibility="public",
    )
    assert camel_res.silver_rows == 1
    camel_cols = pq.read_schema(camel_pq).names
    for stripped in ("imprintedid", "imprintedid_1", "imprinted_id", "scannerid", "dbid"):
        assert stripped not in camel_cols
    assert "storagelocation" in camel_cols

    non_rla_imp = tmp_path / "non_rla_imp.csv"
    non_rla_imp.write_text("County,ImprintedId,Votes\nAdams,102-1,5\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cvr_ballot_level_blocked"):
        duckdb_stream_csv_to_parquet(
            non_rla_imp,
            tmp_path / "non_rla_imp.parquet",
            source_r2_key="raw/co/plain.csv",
            source_sha256="e" * 64,
            visibility="public",
        )

    # 5. ES&S CSV with 5th ballot having Redacted cell stays intact; 10-row banner RLA rejected.
    ess_redacted = [
        "Precinct,Ballot Style,President,Governor",
        "Pct 1,Style 1,Alice,Bob",
        "Pct 1,Style 1,Alice,Bob",
        "Pct 2,Style 1,Alice,Bob",
        "Pct 2,Style 1,Alice,Bob",
        "Pct 3,Pct 3,Redacted,",
    ]
    ess_res = aggregate_cvr_delimited_lines(ess_redacted, source_r2_key="raw/co/ess.csv")
    assert int(ess_res["votes"].sum()) == 9

    banner_csv_lines = ["No Data,No Data,No Data\n" for _ in range(9)] + [
        "contest_name,choice,consensus,storage_location\n",
        "Governor,Alice,YES,box 1\n",
    ]
    assert is_non_cvr_summary_or_log_csv(banner_csv_lines) is True
    assert aggregate_cvr_delimited_lines(iter(banner_csv_lines), source_r2_key="raw/rla.csv").empty

    # 6. Mixed workbook (Sheet 1 = RLA summary w/ No Data + ImprintedId, Sheet 2 = ES&S CVR)
    # must reject Sheet 1 BEFORE Dominion-4row detection so Sheet 2 survives.
    mixed_wb = tmp_path / "mixed_rla_ess.xlsx"
    with pd.ExcelWriter(mixed_wb, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["Custer County Summary Report", "No Data", "No Data", "No Data", "No Data"],
                ["Round 1", "No Data", "Number of Ballot Cards Audited: 23", "No Data", "No Data"],
                ["No Discrepancies Recorded", "No Data", "No Data", "No Data", "No Data"],
                ["Ballot Cards Selected", "", "", "", ""],
                ["ImprintedId", "Audited", "Discrepancy", "Disagreement", "Ballot Type"],
            ]
        ).to_excel(writer, sheet_name="RLA", index=False, header=False)
        pd.DataFrame(
            [
                ["Cast Vote Record", "Precinct", "Governor"],
                ["101", "P1", "Alice"],
                ["102", "P1", "Alice"],
            ]
        ).to_excel(writer, sheet_name="CVR", index=False, header=False)
    mixed_cdf = aggregate_ess_xlsx_cvr(mixed_wb, source_r2_key="raw/co/mixed.xlsx")
    assert not mixed_cdf.empty
    assert int(mixed_cdf["votes"].sum()) == 2
    assert set(mixed_cdf["selection_name"]) == {"Alice"}

    # 7. End-to-end _process_mixed_archive_members on Excel fallthrough, binary CVR block,
    #    _RLA_FILENAME_RE banner skip, and forbidden-col fallthrough skip.
    zpath = tmp_path / "mixed_archive.zip"
    rla_xlsx = tmp_path / "m_rla.xlsx"
    with pd.ExcelWriter(rla_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["No Data", "No Data", "No Data", "No Data"],
                ["No Data", "No Data", "No Data", "No Data"],
                ["Audit Random Seed", "92076602804272786701", "", ""],
                ["Rio Grande County Summary Report", "Round 1", "", ""],
                ["county_name", "contest_name", "record_type", "consensus"],
                ["Rio Grande", "Governor", "UPLOADED", "YES"],
            ]
        ).to_excel(writer, sheet_name="Summary", index=False, header=False)

    bin_xlsx = tmp_path / "m_bin.xlsx"
    with pd.ExcelWriter(bin_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(
            [[0, 1, 0, 1, 0, 1, 0], [1, 0, 1, 0, 1, 0, 1], [0, 1, 1, 0, 0, 1, 0]]
        ).to_excel(writer, sheet_name="CVR", index=False, header=False)

    ban_xlsx = tmp_path / "m_ban.xlsx"
    with pd.ExcelWriter(ban_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(
            [["Generated 11/15/2020 12:00", "County", "Votes"], ["Adams", "Adams", "12"]]
        ).to_excel(writer, sheet_name="Report", index=False, header=False)

    forb_xlsx = tmp_path / "m_forb.xlsx"
    with pd.ExcelWriter(forb_xlsx, engine="openpyxl") as writer:
        pd.DataFrame(
            [
                ["No Data", "No Data", "No Data"],
                ["cvr_number", "ballot_style", "empty_votes"],
                ["1", "BS1", ""],
            ]
        ).to_excel(writer, sheet_name="CVR", index=False, header=False)

    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(rla_xlsx, "2022/cvr_co_rla_summary.xlsx")
        zf.write(bin_xlsx, "2022/county_cvr.xlsx")
        zf.write(ban_xlsx, "2022/R1_ActivityReport.xlsx")
        zf.write(forb_xlsx, "2022/cvr_empty_forbidden.xlsx")

    arch = ChunkedArchive(
        base_key="raw/fetched-tier-bc/nealmcb_auditcenter/test_mixed.zip",
        slug="test_mixed",
        category="canvass",
        source_group="nealmcb_auditcenter",
        source_trust="civic_or_academic_reference",
        parts=(
            ChunkPart(
                r2_key="raw/fetched-tier-bc/nealmcb_auditcenter/test_mixed.zip.part000",
                part_index=0,
                sha256="f" * 64,
                stored_bytes=1024,
                license_class="public",
                quarantine_reason="",
                route="chunked",
                source_group="nealmcb_auditcenter",
                source_trust="civic_or_academic_reference",
                vendor_hint="",
            ),
        ),
        total_bytes=1024,
    )
    stage_dir = tmp_path / "mixed_stage"
    work_tmp = tmp_path / "mixed_work"
    work_tmp.mkdir(parents=True, exist_ok=True)
    res_mix = _process_mixed_archive_members(
        arch,
        zpath,
        "f" * 64,
        tab_prefix="c4_tab",
        cvr_prefix="c4_cvr",
        gis_prefix="c4_gis",
        pdf_prefix=None,
        pdf_accumulator=None,
        tmp_root=work_tmp,
        stage_dir=stage_dir,
        client=None,
        bucket=DEFAULT_RAW_BUCKET,
        upload=False,
        keep_local=True,
    )
    assert res_mix["status"] == "processed"
    assert res_mix["processed_members"] == 1
    assert res_mix["skipped_members"] == 3
    assert not (stage_dir / "silver" / "v1" / "cvr_canonical").exists()

    # Only the legitimate CO RLA summary table survived into silver/v1/tabular and passes audit!
    emitted_tabs = list((stage_dir / "silver" / "v1" / "tabular").glob("*.parquet"))
    assert len(emitted_tabs) == 1
    tab_df = pd.read_parquet(emitted_tabs[0])
    assert set(tab_df["source_member"]) == {"2022/cvr_co_rla_summary.xlsx::Summary"}
    assert set(tab_df["county_name"]) == {"Rio Grande"}
    mix_audit = audit_silver_directory(
        stage_dir / "silver" / "v1", require_receipts=True, workers=2
    )
    assert mix_audit["verdict"] == "PASS"
    assert mix_audit["p0_failure_count"] == 0

    # Batch-count manifest comparison retains scanner_id entity key while routing to tabular.
    batch_csv = tmp_path / "batch_count_comparison.csv"
    batch_csv.write_text(
        "county_name,scanner_id,batch_id,count_per_manifest,count_per_cvr_file,difference\n"
        "Adams,101,1,500,500,0\n",
        encoding="utf-8",
    )
    batch_pq = tmp_path / "batch_cmp.parquet"
    batch_res = duckdb_stream_csv_to_parquet(
        batch_csv,
        batch_pq,
        source_r2_key="raw/nealmcb_auditcenter_repo.zip",
        source_sha256="e" * 64,
        source_member="2020/general/batch_count_comparison.csv",
        visibility="public",
    )
    assert batch_res.silver_rows == 1
    assert "scanner_id" in pq.read_schema(batch_pq).names


def test_excel_phantom_column_n_trim_and_cvr_meta_tokens() -> None:
    """Trim empty ColumnN Excel padding while keeping data-bearing ColumnN and real titles."""
    hdr = ["county_name", "Column1"] + [f"Column{i}" for i in range(2, 51)]
    r1 = ["Adams", "kept_val"] + [""] * 49
    r2 = ["Boulder", ""] + ["   "] * 49
    raw_df = pd.DataFrame([hdr, r1, r2])
    cleaned, receipt = _normalize_excel_sheet_with_stats(raw_df, sheet_name="Discrepancies")
    assert list(cleaned.columns) == ["county_name", "Column1"]
    assert cleaned["Column1"].tolist() == ["kept_val", ""]
    assert receipt.col_count == 2

    # Tight CVR meta token coverage (positive & negative controls).
    for meta_tok in ("contest", "county", "Discrepancy Reason", "discrepancy_reason"):
        assert is_cvr_meta_column(meta_tok) is True
    for real_tok in ("County Commissioner", "District Contest", "Governor"):
        assert is_cvr_meta_column(real_tok) is False
