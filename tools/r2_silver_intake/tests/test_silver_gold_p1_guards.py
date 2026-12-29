"""Focused Wave G3a P1 regression and fail-closed gate tests for Silver-to-Gold rollups."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli import sha256_and_md5_file
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    CVR_FORENSICS_FILENAME,
    CVR_FORENSICS_SCHEMA,
    CVR_FORENSICS_TABLE,
    RollupGateError,
)
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA
from r2_silver_intake.intake.adapters import ELECTION_RESULTS_ARROW_SCHEMA as ENR_SCHEMA
from r2_silver_intake.intake.adapters import PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA as PDF_SUMMARY_SCHEMA
from r2_silver_intake.intake.gold_bridge_geo import (
    default_max_election_year,
    is_us_presidential_contest,
    resolve_silver_geo,
)


def _cvr_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "vendor_format": "dominion_json",
        "source_r2_key": "raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024_general_cvr.csv",
        "source_sha256": "1" * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": False,
        "jurisdiction_name": "",
        "election_label": "2024 General Election",
        "contest_name": "President and Vice President",
        "selection_name": "Candidate A",
        "ballot_type": "Election Day",
        "votes": 120,
        "is_undervote": False,
        "is_overvote": False,
        "is_writein": False,
    }
    base.update(overrides)
    return base


def _enr_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_r2_key": "raw/fetched-tier-bc/chrome_xhr_dec23/ga_export_11032026.json.gz",
        "source_trust": "official_or_primary",
        "election_name": "November 3, 2026 - General & Special Elections",
        "election_date": "2026-11-03",
        "state_abbr": "GA",
        "jurisdiction_name": "Miller",
        "contest_name": "Governor",
        "contest_type": "candidate",
        "choice_name": "Jane Doe",
        "party": "Democratic",
        "vote_type": "Election Day",
        "votes": 300,
        "precincts_participating": 10,
        "precincts_reported": 10,
        "vendor_total_votes": None,
        "is_virtual_precinct": False,
        "jurisdiction_level": "county",
        "is_summary": False,
    }
    base.update(overrides)
    return base


def _pdf_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_r2_key": (
            "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/tx/"
            "clay_20231107_ballot_images_cvr.zip.gz::PRECINCT 17/NONPARTISAN/2030c.pdf"
        ),
        "source_sha256": "5" * 64,
        "source_group": "official_county_cvr",
        "source_trust": "official_or_primary",
        "doc_category": "official_election_pdf",
        "page_count": 2,
        "extracted_pages": 2,
        "mean_chars_per_page": 100.0,
        "needs_ocr": False,
        "pii_flagged": False,
        "detected_years_json": "[2030]",
        "title_preview": "Cast Vote Record: 2,030 Tabulator CVR: dbb2018ce77780fa",
        "extractor_tool": "pdftotext",
    }
    base.update(overrides)
    return base


def test_election_type_keeps_explicit_general_above_special_and_nov_below_special() -> None:
    """Explicit general wins over '& Special'; November heuristics never override special/muni."""
    ga_gen = resolve_silver_geo(
        "raw/fetched-tier-bc/chrome_xhr_dec23/ga_export_11032026.json.gz",
        election_label="November 3, 2026 - General & Special Elections",
        jurisdiction_name="Miller",
        state_abbr="GA",
    )
    assert (ga_gen.geo_code, ga_gen.election_year, ga_gen.election_type) == (
        "13201",
        2026,
        "general",
    )

    shelby_gen = resolve_silver_geo(
        "raw/fetched-tier-bc/tier24a_offyear_law_fec/tn_shelby_2026_11.json",
        election_label="General Elections and Municipal Elections",
        jurisdiction_name="Shelby",
        state_abbr="TN",
    )
    assert shelby_gen.election_type == "general"

    # Negative controls: November date alone must NOT override explicit special/municipal/coord.
    bartow = resolve_silver_geo(
        "raw/fetched-tier-bc/ga_cvr_forensics/2019.zip",
        election_label="Bartow Nov 2019 Municipal and Special Election",
        state_abbr="GA",
    )
    assert bartow.election_type == "special"

    nov_special = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_oh/oh_franklin_2022.csv",
        election_label="November 8, 2022 Special Election",
    )
    assert nov_special.election_type == "special"

    nov_muni = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_nj/nj_hudson_2025.csv",
        election_label="November 4, 2025 Municipal Election",
    )
    assert nov_muni.election_type == "municipal"

    nov_coord = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_co/co_mesa_2023.csv",
        election_label="November 7, 2023 Coordinated Election",
    )
    assert nov_coord.election_type == "coordinated"

    # Explicit special runoff / recall still stays special.
    recall = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_ca/ca_alameda_2021_recall.csv",
        election_label="2021 General Recall Election",
    )
    assert recall.election_type == "special"


@pytest.mark.parametrize(
    "source_r2_key",
    [
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__humboldt__CVRExport_3_29_2022_11_43_00_AM.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/pre2024__nevada__CVRExport_12_12_2022_05_34_00_PM.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/or/pre2024__marion__marion_or_CVR_Export-7-12-2022.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/dallas__my_files-2022-09-25T061208Z.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/titus__CVRExport_8_23_2022_01_00_00_PM.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/montrose__CVR_Export.xlsx-2022-7-21_2.33.15.xlsx",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/az/Maricopa__CVR_Export_20210115215132.zip",
    ],
)
def test_upload_and_export_timestamps_do_not_leak_election_year(source_r2_key: str) -> None:
    """Stripped upload/export stamps in leaf must never re-enter via unstripped outer_key."""
    res = resolve_silver_geo(source_r2_key, max_election_year=2026)
    assert res.election_year is None


def test_ak_export_and_mm_yy_general_and_clock_di_year_cap() -> None:
    """AK export date, MM-YY general labels, and clock-injected upper year bounds work cleanly."""
    ak = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_ak/ak/ak_cvr_rcv_summary/cvr_export_20241130154411.zip",
        max_election_year=2026,
    )
    assert (ak.geo_code, ak.resolution_method, ak.election_year, ak.election_type) == (
        "STATE:AK",
        "statewide_explicit",
        2024,
        "general",
    )

    ak_future = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_ak/ak/ak_cvr_rcv_summary/cvr_export_20271130154411.zip",
        max_election_year=2026,
    )
    assert ak_future.election_year is None

    # Clock DI accepts 2027 elections once the calendar reaches 2027.
    assert default_max_election_year(date(2027, 11, 2)) == 2027
    future_allowed = resolve_silver_geo(
        "raw/fetched-tier-bc/tier4_serp_nj/nj_camden_11-27_cvr.csv",
        max_election_year=2027,
    )
    got_future = (
        future_allowed.geo_code,
        future_allowed.election_year,
        future_allowed.election_type,
    )
    assert got_future == ("34007", 2027, "general")


def test_us_presidential_contest_classifier_positive_and_negative_controls() -> None:
    """Detect all standard U.S. President spellings without flagging local presidents."""
    for positive in (
        "Presidential Electors",
        "For President and Vice President",
        "President Vice President",
        "President - Vice President",
        "President, Vice President",
        "President / Vice President",
        "U.S. President",
        "United States President",
        "President of the United States",
    ):
        assert is_us_presidential_contest(positive), f"missed positive: {positive}"

    for negative in (
        "Village President Spring Green (907)",
        "Council President for Findlay City",
        "FOR PRESIDENT OF THE FOREST PRESERVE",
        "BOE President (Vote For=1)",
        "School Board President",
        "Borough Council President",
        "Police Jury President",
    ):
        assert not is_us_presidential_contest(negative), f"false positive: {negative}"


def test_geo_recovery_and_strict_statewide_explicit_boundaries() -> None:
    """Portland ME resolves as city; single-county/district/subset files stay state_fallback."""
    portland_me = resolve_silver_geo(
        "raw/tier-bc-harvests/w5_expansion/5b_policy_surveys_dv/raw/"
        "acad_dataverse_hidden_election_colls/rcv_seq/PortlandME_20210608_CharterCommission_tab1.tab"
    )
    assert (portland_me.geo_grain, portland_me.geo_code, portland_me.state_abbr) == (
        "city",
        "CITY:2360545",
        "ME",
    )

    # Case-insensitive RCV report county resolution.
    alameda_lower = resolve_silver_geo(
        "raw/fetched-tier-bc/tier21c_cvr_in_counties/ca/cvr_rcv_mirror/"
        "rcv_report_ca_alameda_2024_11.tar.xz"
    )
    assert (alameda_lower.geo_code, alameda_lower.state_abbr) == ("06001", "CA")

    # Non-statewide files must NOT receive statewide_explicit.
    for key, jname, elabel in (
        (
            "raw/fetched-tier-bc/tier19_final_retries_cvr/me_sos_wayback/"
            "REP_SR58_Additional_CVR_Export_20260618.xlsx",
            "",
            "",
        ),
        (
            "raw/fetched-tier-bc/tier29b_cms_fresh_cvr/ut/"
            "ut_statewide_2026p_disclosure_controlled_cvr.xlsx",
            "",
            "",
        ),
        (
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/hi/"
            "2022-Primary-Election-CVR.zip",
            "HI",
            "",
        ),
        (
            "raw/fetched-tier-bc/tier4_serp_de/cvr_mirror/de_2020_cvr_part5.xlsx",
            "",
            "",
        ),
        # Town row inside RI statewide ENR feed must NOT collapse into STATE:RI.
        (
            "raw/fetched-tier-bc/tier17_github_tally_ncs3/ri_enhanced/"
            "ri_2026g_enhanced_export.json.gz",
            "Barrington",
            "Statewide General Election",
        ),
    ):
        res = resolve_silver_geo(key, election_label=elabel, jurisdiction_name=jname)
        assert res.resolution_method == "state_fallback", f"leaked statewide_explicit for {key}"

    # Genuine statewide RI ENR aggregate row keeps statewide_explicit.
    ri_state = resolve_silver_geo(
        "raw/fetched-tier-bc/tier17_github_tally_ncs3/ri_enhanced/ri_2026g_enhanced_export.json.gz",
        election_label="Statewide General Election",
        jurisdiction_name="Rhode Island",
        state_abbr="RI",
    )
    assert (ri_state.geo_code, ri_state.resolution_method) == ("STATE:RI", "statewide_explicit")


def test_rollup_guards_and_pdf_detected_years_filter(tmp_path: Path) -> None:
    """Rollups reject impossible presidential years, state_fallback, and mixed future PDF years."""
    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    bench_paths = write_benchmarks(tmp_path / "bench")

    cvr_p = in_dir / "p1_cvr.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                _cvr_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024_general_cvr.csv",
                    source_sha256="1" * 64,
                    contest_name="Presidential Electors",
                    votes=100,
                ),
                _cvr_row(
                    source_r2_key=(
                        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/oh/"
                        "Pickaway_2019-2022.zip"
                    ),
                    source_sha256="2" * 64,
                    source_trust="unverified_third_party_mirror",
                    election_label="2022",
                    jurisdiction_name="OH",
                    contest_name="For President and Vice President",
                    votes=28480,
                ),
                _cvr_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_wi/wi_outagamie_2025_cvr.csv",
                    source_sha256="6" * 64,
                    election_label="2025",
                    contest_name="President Vice President",
                    votes=99100,
                ),
                _cvr_row(
                    source_r2_key=(
                        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/ca/"
                        "montrose__Montrose_Primary_2022_CVR_Export.xlsx-2022-7-21_2.33.15.xlsx"
                    ),
                    source_sha256="3" * 64,
                    source_trust="unverified_third_party_mirror",
                    election_label="2022 Montrose County Primary",
                    contest_name="Governor",
                    votes=500,
                ),
                _cvr_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_wi/wi_sauk_2021_cvr.csv",
                    source_sha256="4" * 64,
                    election_label="2021",
                    contest_name="Village President Spring Green",
                    votes=419,
                ),
            ],
            schema=CVR_SCHEMA,
        ),
        cvr_p,
    )

    enr_p = in_dir / "p1_enr.parquet"
    pq.write_table(pa.Table.from_pylist([_enr_row()], schema=ENR_SCHEMA), enr_p)

    pdf_p = in_dir / "p1_pdf_summary.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                _pdf_row(),
                # Valid 2024 audit PDF referencing a future 2030 statutory date must keep 2024!
                _pdf_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_cvr_audit_report.pdf",
                    source_group="tier4_serp_mi",
                    source_sha256="7" * 64,
                    doc_category="post_election_audit",
                    detected_years_json="[2024, 2030]",
                    title_preview="Eaton County Audit Statutory Review",
                ),
            ],
            schema=PDF_SUMMARY_SCHEMA,
        ),
        pdf_p,
    )

    stage = tmp_path / "stage_p1"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/p1_cvr.parquet", cvr_p)],
        enr_files=[enr_p],
        pdf_summary_files=[pdf_p],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
        max_election_year=2026,
    )
    assert all(g["passed"] for g in manifest["gates_report"].values())
    excl = manifest["metrics"]["cvr_exclusions_by_reason"]
    assert excl["impossible_presidential_year"] == 2
    assert excl["unresolved_county_state_fallback"] == 1

    frows = pq.read_table(stage / CVR_FORENSICS_FILENAME).to_pylist()
    assert {(r["Year"], r["geo_code"]) for r in frows} == {(2024, "34007"), (2021, "55111")}

    crows = pq.read_table(stage / mod.COVERAGE_FILENAME).to_pylist()
    assert {(r["Year"], r["geo_code"]) for r in crows if r["geo_code"] in {"48077", "26045"}} == {
        (2023, "48077"),
        (2024, "26045"),
    }


def _rewrite_forensics_and_manifest(
    stage: Path,
    manifest: dict[str, Any],
    mutate_row: dict[str, Any],
) -> dict[str, Any]:
    ftbl_path = stage / CVR_FORENSICS_FILENAME
    rows = pq.read_table(ftbl_path).to_pylist()
    rows[0].update(mutate_row)
    pq.write_table(pa.Table.from_pylist(rows, schema=CVR_FORENSICS_SCHEMA), ftbl_path)
    sha_hex, md5_hex, size_bytes = sha256_and_md5_file(ftbl_path)
    updated = json.loads(json.dumps(manifest))
    for art in updated["artifacts"]:
        if art["table_name"] == CVR_FORENSICS_TABLE:
            art["sha256"] = sha_hex
            art["md5"] = md5_hex
            art["size_bytes"] = size_bytes
            art["mirror_key"] = f"raw/dad_data_mirrors/{sha_hex}/{CVR_FORENSICS_FILENAME}"
    return updated


def test_planted_negative_controls_gate1_year_bounds_and_gate3_impossible_presidential(
    tmp_path: Path,
) -> None:
    """Direct tampered-Parquet negative controls prove Gate 1 & Gate 3 fail closed."""
    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    bench_paths = write_benchmarks(tmp_path / "bench")

    cvr_p = in_dir / "clean_cvr.parquet"
    pq.write_table(pa.Table.from_pylist([_cvr_row()], schema=CVR_SCHEMA), cvr_p)
    enr_p = in_dir / "clean_enr.parquet"
    pq.write_table(pa.Table.from_pylist([_enr_row()], schema=ENR_SCHEMA), enr_p)
    pdf_p = in_dir / "clean_pdf_summary.parquet"
    pq.write_table(pa.Table.from_pylist([_pdf_row()], schema=PDF_SUMMARY_SCHEMA), pdf_p)

    stage = tmp_path / "stage_neg"
    base_manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/clean_cvr.parquet", cvr_p)],
        enr_files=[enr_p],
        pdf_summary_files=[pdf_p],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
        max_election_year=2026,
    )

    # Planted negative control 1: future Year > max_election_year trips Gate 1.
    m_future = _rewrite_forensics_and_manifest(stage, base_manifest, {"Year": 2027})
    with pytest.raises(RollupGateError, match="gate_01_schema_and_pks"):
        mod.validate_rollups_and_gates(
            stage,
            m_future,
            build_metrics=m_future["metrics"],
            canary_targets=True,
            max_election_year=2026,
        )

    # Planted negative control 2: pre-2000 Year < MIN_ELECTION_YEAR trips Gate 1.
    m_old = _rewrite_forensics_and_manifest(stage, base_manifest, {"Year": 1999})
    with pytest.raises(RollupGateError, match="gate_01_schema_and_pks"):
        mod.validate_rollups_and_gates(
            stage,
            m_old,
            build_metrics=m_old["metrics"],
            canary_targets=True,
            max_election_year=2026,
        )

    # Planted negative control 3: non-presidential Year with Presidential contest trips Gate 3.
    m_pres = _rewrite_forensics_and_manifest(
        stage,
        base_manifest,
        {"Year": 2022, "top_contest_name": "President and Vice President"},
    )
    with pytest.raises(RollupGateError, match="gate_03_trust_and_non_pooling"):
        mod.validate_rollups_and_gates(
            stage,
            m_pres,
            build_metrics=m_pres["metrics"],
            canary_targets=True,
            max_election_year=2026,
        )
