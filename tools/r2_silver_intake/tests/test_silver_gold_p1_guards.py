"""Focused Wave G3a P1 regression and fail-closed gate tests for Silver-to-Gold rollups."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli import sha256_and_md5_file
from r2_silver_intake.cli.silver_gold_rollup_cvr import _contest_pools
from r2_silver_intake.cli.silver_gold_rollup_schemas import (
    CVR_FORENSICS_FILENAME,
    CVR_FORENSICS_SCHEMA,
    CVR_FORENSICS_TABLE,
    RollupGateError,
)
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA
from r2_silver_intake.intake.adapters import ELECTION_RESULTS_ARROW_SCHEMA as ENR_SCHEMA
from r2_silver_intake.intake.adapters import PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA as PDF_SUMMARY_SCHEMA
from r2_silver_intake.intake.adapters.cvr_canonical import aggregate_dominion_4row_csv
from r2_silver_intake.intake.gold_bridge_cycle import (
    default_max_election_year,
    is_multi_year_cvr_bundle,
    is_us_presidential_contest,
)
from r2_silver_intake.intake.gold_bridge_geo import resolve_silver_geo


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
    assert excl["multi_year_cvr_bundle"] == 1
    assert excl["impossible_presidential_year"] == 1
    assert excl["unresolved_county_state_fallback"] == 1

    frows = pq.read_table(stage / CVR_FORENSICS_FILENAME).to_pylist()
    assert {(r["Year"], r["geo_code"]) for r in frows} == {(2024, "34007"), (2021, "55111")}

    crows = pq.read_table(stage / mod.COVERAGE_FILENAME).to_pylist()
    assert {(r["Year"], r["geo_code"]) for r in crows if r["geo_code"] in {"48077", "26045"}} == {
        (2023, "48077"),
        (2024, "26045"),
    }


def _stage_cvr(stage: Path, *rows: dict[str, Any]) -> dict[str, Any]:
    cvr = stage / "cvr.parquet"
    if rows:
        pq.write_table(pa.Table.from_pylist(list(rows), schema=CVR_SCHEMA), cvr)
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/cvr.parquet", cvr)] if rows else [],
        enr_files=[],
        pdf_summary_files=[],
        benchmark_paths=write_benchmarks(stage / "bench"),
        mirror_stage_dir=stage,
    )
    saved = json.loads((stage / "mirror_manifest.json").read_text(encoding="utf-8"))
    assert saved == manifest
    return saved


@pytest.mark.parametrize("votes, expected", [(5, None), (25, 25)])
def test_rcv_manifest_follows_county_mask(tmp_path: Path, votes: int, expected: int | None) -> None:
    saved = _stage_cvr(tmp_path, _cvr_row(ballot_type="rcv_rank_1", votes=votes))
    [county] = pq.read_table(tmp_path / CVR_FORENSICS_FILENAME).to_pylist()
    [method] = pq.read_table(tmp_path / mod.CVR_BALLOT_METHOD_FILENAME).to_pylist()
    assert county["top_contest_ballots_evaluated"] == expected
    assert county["all_contests_ballot_evaluations"] == expected
    assert method["county_total_ballots"] == method["ballots_cast"] == expected
    assert method["is_suppressed"] is (expected is None)
    metrics = saved["metrics"]
    for field in ("rcv_rank1_raw_votes", "rcv_rank1_retained_votes"):
        assert metrics[field] == expected
        assert type(metrics[field]) is type(expected)
    assert metrics["rcv_rank1_conserved"] is True
    assert metrics["rcv_k11_masked"] is (expected is None)
    if expected is None:
        assert not re.search(r"\b5\b", json.dumps([metrics, saved["gates_report"]]))


@pytest.mark.parametrize("small_type, expected", [("rcv_rank_1", None), ("Election Day", 25)])
def test_rcv_total_hidden_only_if_masked_county_contributes(
    tmp_path: Path, small_type: str, expected: int | None
) -> None:
    small = _cvr_row(ballot_type=small_type, votes=5)
    visible = _cvr_row(
        source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_hudson_2024_general_cvr.csv",
        source_sha256="2" * 64,
        ballot_type="rcv_rank_1",
        votes=25,
    )
    metrics = _stage_cvr(tmp_path, small, visible)["metrics"]
    methods = pq.read_table(tmp_path / mod.CVR_BALLOT_METHOD_FILENAME)
    assert methods["county_total_ballots"].to_pylist() == [None, 25]
    assert metrics["rcv_k11_masked"] is (expected is None)
    assert metrics["rcv_rank1_raw_votes"] == metrics["rcv_rank1_retained_votes"] == expected


def test_no_cvr_files_preserve_zero_counts(tmp_path: Path) -> None:
    metrics = _stage_cvr(tmp_path)["metrics"]
    assert metrics["rcv_rank1_raw_votes"] == metrics["rcv_rank1_retained_votes"] == 0
    assert metrics["rcv_k11_masked"] is False
    assert metrics["rcv_rank1_conserved"] is True


@pytest.mark.parametrize(
    "ranked, plain, votes, early",
    [
        ("Mail", "Provisional", 50, 0),
        ("Provisional", "Election Day", 5, 0),
        ("Mail", "Provisional", 50, 200),
    ],
)
def test_dominion_rcv_manifest_protects_hidden_methods_with_visible_total(
    tmp_path: Path, ranked: str, plain: str, votes: int, early: int
) -> None:
    lines = [
        "2024 General Election,5.17.18.1,,,",
        ",,,Mayor (RCV),Mayor (RCV)",
        ",,,Alice,Undervote",
        "CvrNumber,Precinct,Ballot Type,ColA,ColB",
        *(f"{i},P01,{ranked},1,0" for i in range(votes)),
        *(f"{i},P01,{plain},0,1" for i in range(votes, 55)),
        *(f"{i},P01,Early,0,1" for i in range(55, 55 + early)),
    ]
    rows = aggregate_dominion_4row_csv(lines, source_r2_key=_cvr_row()["source_r2_key"])
    assert rows.set_index("ballot_type").at[f"{ranked}|rcv_rank_1", "votes"] == votes
    saved = _stage_cvr(tmp_path, *rows.to_dict("records"))
    methods = pq.read_table(tmp_path / mod.CVR_BALLOT_METHOD_FILENAME).to_pylist()
    assert [m["ballots_cast"] for m in methods if m["is_suppressed"]] == [None, None]
    assert {m["county_total_ballots"] for m in methods} == {55 + early}
    [county] = pq.read_table(tmp_path / CVR_FORENSICS_FILENAME).to_pylist()
    assert county["top_contest_ballots_evaluated"] == 55 + early
    metrics = saved["metrics"]
    assert metrics["rcv_k11_masked"] is True
    assert metrics["rcv_rank1_raw_votes"] is metrics["rcv_rank1_retained_votes"] is None
    mismatch = dict(metrics, rcv_rank1_raw_votes=votes, rcv_rank1_retained_votes=votes - 1)
    with pytest.raises(RollupGateError, match="gate_05") as failure:
        mod.validate_rollups_and_gates(tmp_path, saved, build_metrics=mismatch)
    assert not re.search(rf"\b({votes}|{votes - 1})\b", json.dumps(failure.value.gates_report))


def test_small_rcv_total_hidden_even_when_county_excluded(tmp_path: Path) -> None:
    row = _cvr_row(
        source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2022_general_cvr.csv",
        election_label="2022 General",
        ballot_type="rcv_rank_1",
        votes=5,
    )
    metrics = _stage_cvr(tmp_path, row)["metrics"]
    assert metrics["cvr_exclusions_by_reason"]["impossible_presidential_year"] == 1
    assert pq.read_table(tmp_path / mod.CVR_BALLOT_METHOD_FILENAME).num_rows == 0
    assert metrics["rcv_k11_masked"] is True
    assert metrics["rcv_rank1_raw_votes"] is metrics["rcv_rank1_retained_votes"] is None


@pytest.mark.parametrize("bad", [None, [], "invalid", object()])
def test_gate_6_rejects_malformed_manifest_metrics(tmp_path: Path, bad: Any) -> None:
    saved = _stage_cvr(tmp_path)
    with pytest.raises(RollupGateError, match="gate_06"):
        mod.validate_rollups_and_gates(
            tmp_path, saved | {"metrics": bad}, build_metrics=saved["metrics"]
        )


@pytest.mark.parametrize("bad", [1, 5, 10, -1, False, True, 25.0, "25"])
def test_gate_6_checks_unmasked_manifest_independently(tmp_path: Path, bad: Any) -> None:
    saved = _stage_cvr(tmp_path, _cvr_row(ballot_type="rcv_rank_1", votes=25))
    clean = saved["metrics"]
    saved["metrics"] = dict(clean, rcv_rank1_raw_votes=bad)
    with pytest.raises(RollupGateError, match="gate_06"):
        mod.validate_rollups_and_gates(tmp_path, saved, build_metrics=clean)


def test_masked_rcv_mismatch_fails_without_disclosing_counts(tmp_path: Path) -> None:
    saved = _stage_cvr(tmp_path, _cvr_row(ballot_type="rcv_rank_1", votes=5))
    metrics = dict(saved["metrics"], rcv_rank1_raw_votes=5, rcv_rank1_retained_votes=4)
    with pytest.raises(RollupGateError, match="gate_05") as failure:
        mod.validate_rollups_and_gates(tmp_path, saved, build_metrics=metrics)
    report = failure.value.gates_report
    assert "conservation mismatch" in report["gate_05_rcv_conservation_and_multiseat"]["errors"][0]
    assert not re.search(r"\b[45]\b", json.dumps(report))


@pytest.mark.parametrize(
    "field, value",
    [("rcv_rank1_raw_votes", 5), ("rcv_rank1_retained_votes", 5), ("rcv_k11_masked", False)],
)
def test_gate_6_rejects_exposed_rcv_count(tmp_path: Path, field: str, value: int | bool) -> None:
    saved = _stage_cvr(tmp_path, _cvr_row(ballot_type="rcv_rank_1", votes=5))
    metrics = dict(saved["metrics"], rcv_rank1_raw_votes=5, rcv_rank1_retained_votes=5)
    saved["metrics"][field] = value
    with pytest.raises(RollupGateError, match="gate_06") as failure:
        mod.validate_rollups_and_gates(tmp_path, saved, build_metrics=metrics)
    assert not re.search(r"\b5\b", json.dumps(failure.value.gates_report))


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

    for changes, gate in (
        ({"Year": 2027}, "gate_01_schema_and_pks"),
        ({"Year": 1999}, "gate_01_schema_and_pks"),
        (
            {"Year": 2022, "top_contest_name": "President and Vice President"},
            "gate_03_trust_and_non_pooling",
        ),
    ):
        tampered = _rewrite_forensics_and_manifest(stage, base_manifest, changes)
        with pytest.raises(RollupGateError, match=gate):
            mod.validate_rollups_and_gates(
                stage,
                tampered,
                build_metrics=tampered["metrics"],
                canary_targets=True,
                max_election_year=2026,
            )


def test_contest_pools_does_not_collapse_primaries_but_still_screens_multiseat() -> None:
    """_contest_pools never collapses to down-ballot tie clusters yet still caps >=1.5x outliers."""

    def contest(name: str, ballots: float) -> dict[str, Any]:
        return {"contest_name": name, "contest_ballots": ballots, "is_multi_seat_pattern": False}

    # Branch County MI pattern (candidate_selections_only): 7,520 top vs 4 tiny races tied at 5.
    branch_contests = [
        {
            "contest_name": "Library Millage",
            "contest_ballots": 7520.0,
            "is_multi_seat_pattern": False,
        },
        {"contest_name": "US House REP", "contest_ballots": 6301.0, "is_multi_seat_pattern": False},
        {"contest_name": "Governor REP", "contest_ballots": 6273.0, "is_multi_seat_pattern": False},
        *(contest(f"Bethel Twp {i}", 5.0) for i in range(4)),
    ]
    pool, _ = _contest_pools(branch_contests, bench_f=None)
    assert max(c["contest_ballots"] for c in pool) == 7520.0

    # Dade County GA primary pattern: 2,477 nonpartisan vs 3 REP at 2,007 (1.23x).
    dade_contests = [
        {"contest_name": "SPLOST", "contest_ballots": 2477.0, "is_multi_seat_pattern": False},
        *(contest(f"REP Race {i}", 2007.0) for i in range(3)),
    ]
    pool_dade, _ = _contest_pools(dade_contests, bench_f=None, election_type="primary")
    assert max(c["contest_ballots"] for c in pool_dade) == 2477.0

    # Rural county primary (e.g. Lincoln NV / Phillips CO): 3 DEM races tied at 111 must NEVER
    # clip the larger 1,000-vote REP primary ballot style.
    partisan_primary = [
        {
            "contest_name": "Governor - REP",
            "contest_ballots": 1020.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "US Senate - REP",
            "contest_ballots": 985.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"DEM Race {i}", 111.0) for i in range(3)),
    ]
    pool_prim, _ = _contest_pools(partisan_primary, bench_f=None, election_type="primary")
    assert max(c["contest_ballots"] for c in pool_prim) == 1020.0

    # Tiny down-ballot tie (53 vs 50,000) must NOT collapse (<10% of top).
    san_joaquin = [
        {"contest_name": "Governor", "contest_ballots": 50000.0, "is_multi_seat_pattern": False},
        {"contest_name": "US Senate", "contest_ballots": 49100.0, "is_multi_seat_pattern": False},
        *(
            {"contest_name": f"Local {i}", "contest_ballots": 53.0, "is_multi_seat_pattern": False}
            for i in range(3)
        ),
    ]
    pool_sj, _ = _contest_pools(san_joaquin, bench_f=None)
    assert max(c["contest_ballots"] for c in pool_sj) == 50000.0

    # Genuine unlabeled multi-seat / RCV inflation (3,000 vs three 1,000 races) IS capped.
    multiseat = [
        {
            "contest_name": "Unlabeled Multi Seat",
            "contest_ballots": 3000.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"Statewide {i}", 1000.0) for i in range(3)),
    ]
    pool_ms, _ = _contest_pools(multiseat, bench_f=None)
    assert max(c["contest_ballots"] for c in pool_ms) == 1000.0

    # >10x Garfield CO pattern (11x inflation above 62,492 cluster) IS capped.
    garfield = [
        {
            "contest_name": "Presidential Electors",
            "contest_ballots": 687412.0,
            "is_multi_seat_pattern": False,
        },
        {"contest_name": "US Senator", "contest_ballots": 187476.0, "is_multi_seat_pattern": False},
        {"contest_name": "CC3", "contest_ballots": 62492.0, "is_multi_seat_pattern": False},
        {"contest_name": "Supreme Ct", "contest_ballots": 62492.0, "is_multi_seat_pattern": False},
        {"contest_name": "Prop 115", "contest_ballots": 62492.0, "is_multi_seat_pattern": False},
    ]
    pool_gf, _ = _contest_pools(garfield, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_gf) == 62492.0

    # Portage WI (0.88% spread around 30,303) & Charlevoix MI (1.48x) ARE capped.
    portage = [
        {
            "contest_name": "School Board Stevens Point",
            "contest_ballots": 71722.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "Statewide Referendum",
            "contest_ballots": 30303.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "Justice Supreme Ct",
            "contest_ballots": 30291.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "State Superintendent",
            "contest_ballots": 30121.0,
            "is_multi_seat_pattern": False,
        },
    ]
    pool_pw, _ = _contest_pools(portage, bench_f=None, election_type="municipal")
    assert max(c["contest_ballots"] for c in pool_pw) == 30303.0

    charlevoix = [
        {
            "contest_name": "ISD Board Member",
            "contest_ballots": 50760.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"State {i}", 34206.0) for i in range(3)),
    ]
    pool_ch, _ = _contest_pools(charlevoix, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_ch) == 34206.0

    # Primary multi-seat spikes (Bastrop TX 4.0x, Nevada CA 4.0x) ARE capped,
    # while universal nonpartisan primary pairs (Bay FL 2x29,827, Palm Beach 2x235,579) survive.
    bastrop = [
        {"contest_name": "REP Justice", "contest_ballots": 36752.0, "is_multi_seat_pattern": False},
        {
            "contest_name": "Supreme Court",
            "contest_ballots": 27564.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"REP State {i}", 9188.0) for i in range(3)),
    ]
    pool_ba, _ = _contest_pools(bastrop, bench_f=None, election_type="primary")
    assert max(c["contest_ballots"] for c in pool_ba) == 9188.0

    bay_fl = [
        {
            "contest_name": "REP State Rep D6",
            "contest_ballots": 29827.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "School Board D2",
            "contest_ballots": 29827.0,
            "is_multi_seat_pattern": False,
        },
        *(
            {"contest_name": f"DEM {i}", "contest_ballots": 6755.0, "is_multi_seat_pattern": False}
            for i in range(3)
        ),
    ]
    pool_bf, _ = _contest_pools(bay_fl, bench_f=None, election_type="primary")
    assert max(c["contest_ballots"] for c in pool_bf) == 29827.0

    # Non-primary paired RCV/multi-seat spikes (AK 2026 2x RCV, SF 4x BOE + Community College)
    # MUST still be capped when the countywide sheet cluster is >= 20% of top_count.
    sf_2024 = [
        {
            "contest_name": "MEMBER, BOARD OF EDUCATION",
            "contest_ballots": 1371692.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "MEMBER, COMMUNITY COLLEGE BOARD",
            "contest_ballots": 1370000.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"Prop {i}", 342827.0) for i in range(3)),
    ]
    pool_sf, _ = _contest_pools(sf_2024, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_sf) == 342827.0

    ak_2026 = [
        {
            "contest_name": "Governor / Lieutenant Governor",
            "contest_ballots": 580987.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "U.S. Representative",
            "contest_ballots": 580500.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"BM#{i}", 290217.0) for i in range(3)),
    ]
    pool_ak, _ = _contest_pools(ak_2026, bench_f=None, election_type="general")
    assert max(c["contest_ballots"] for c in pool_ak) == 290217.0

    # Negative controls for deep sub-county municipal/school-district staircases:
    # Bexar TX 2025 (244,314 San Antonio Mayor + 12 intermediate cities + 3 Olmos Park at 241),
    # Allegan MI 2022 primary (27,228 county millage + 12 intermediate + 3 school at 4,440), and
    # Wyandot OH 2021 (6,171 + 5 intermediate non-integer steps + 3 village measures at 1,103).
    bexar_2025 = [
        {
            "contest_name": "Mayor — City of San Antonio",
            "contest_ballots": 244314.0,
            "is_multi_seat_pattern": False,
        },
        *(
            {
                "contest_name": f"City District {i}",
                "contest_ballots": float(20000 - i * 1500),
                "is_multi_seat_pattern": False,
            }
            for i in range(12)
        ),
        *(contest(f"Olmos Park Place {i}", 241.0) for i in range(3)),
    ]
    pool_bx, _ = _contest_pools(bexar_2025, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_bx) == 244314.0

    allegan_2022 = [
        {
            "contest_name": "County Senior Citizen Services Millage",
            "contest_ballots": 27228.0,
            "is_multi_seat_pattern": False,
        },
        *(
            {
                "contest_name": f"Intermediate {i}",
                "contest_ballots": float(19352 - i * 1100),
                "is_multi_seat_pattern": False,
            }
            for i in range(12)
        ),
        *(contest(f"Wayland School {i}", 4440.0) for i in range(3)),
    ]
    pool_al, _ = _contest_pools(allegan_2022, bench_f=None, election_type="primary")
    assert max(c["contest_ballots"] for c in pool_al) == 27228.0

    wyandot_2021 = [
        {
            "contest_name": "Upper Sandusky BOE",
            "contest_ballots": 6171.0,
            "is_multi_seat_pattern": False,
        },
        {"contest_name": "Mid 1", "contest_ballots": 4412.0, "is_multi_seat_pattern": False},
        {"contest_name": "Mid 2", "contest_ballots": 3405.0, "is_multi_seat_pattern": False},
        {"contest_name": "Mid 3", "contest_ballots": 2554.0, "is_multi_seat_pattern": False},
        {"contest_name": "Mid 4", "contest_ballots": 1771.0, "is_multi_seat_pattern": False},
        {"contest_name": "Mid 5", "contest_ballots": 1771.0, "is_multi_seat_pattern": False},
        {"contest_name": "Gas Agg 0", "contest_ballots": 1103.0, "is_multi_seat_pattern": False},
        {"contest_name": "Gas Agg 1", "contest_ballots": 1103.0, "is_multi_seat_pattern": False},
        {"contest_name": "Gas Agg 2", "contest_ballots": 1096.0, "is_multi_seat_pattern": False},
    ]
    pool_wy, _ = _contest_pools(wyandot_2021, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_wy) == 6171.0

    # Deeper idx 3..8 tight 0.1% sheet plateau (Bexar TX 2022 8.31x, Wayne MI 2020 7.5x) IS capped.
    bexar_2022 = [
        {
            "contest_name": "State Representative",
            "contest_ballots": 4515243.0,
            "is_multi_seat_pattern": False,
        },
        {
            "contest_name": "State Senator",
            "contest_ballots": 2169260.0,
            "is_multi_seat_pattern": False,
        },
        {"contest_name": "US Rep", "contest_ballots": 1444203.0, "is_multi_seat_pattern": False},
        {"contest_name": "SBOE", "contest_ballots": 1082428.0, "is_multi_seat_pattern": False},
        {"contest_name": "Member", "contest_ballots": 869536.0, "is_multi_seat_pattern": False},
        {"contest_name": "Justice", "contest_ballots": 602713.0, "is_multi_seat_pattern": False},
        {
            "contest_name": "District 21",
            "contest_ballots": 600382.0,
            "is_multi_seat_pattern": False,
        },
        *(contest(f"Statewide {i}", 543072.0) for i in range(4)),
    ]
    pool_bx22, _ = _contest_pools(bexar_2022, bench_f=None, election_type="unknown")
    assert max(c["contest_ballots"] for c in pool_bx22) == 602713.0


def test_multi_year_cvr_bundle_quarantines_pre_dedup_and_preserves_single_year_sibling(
    tmp_path: Path,
) -> None:
    """Multi-year CVR bundles quarantine BEFORE Stage 2 dedup so valid siblings survive."""
    for bundle in (
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__wood__Wood_CVR_2019-2022.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__clark__Clark_OH_CVRs_Nov2020_Nov2021_May2022.cvr.zip",
        "raw/fetched-tier-bc/tier29e_final_pickups/ga/vdb_Georgia_Tattnall_Tattnall_2020-2022.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/fl/pre2024__osceola__Osceola_CVR_s_2016-2020.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/2022_primaries/or/clatsop_or_2022_primary__Clapsop_OR_2020_Primary.csv.gz",
    ):
        assert is_multi_year_cvr_bundle(bundle, max_election_year=2026), bundle

    for single in (
        "raw/fetched-tier-bc/ga_cvr_forensics/2024-11-05-general.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__eagle__Eagle_2020_County_General_CVR_Redacted_for_CORA_7.25.2022.xlsx-2022-8-30_23.3.44.xlsx",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/Eagle_2020_General_CVR_FOIA_2022.zip",
        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/pre2024__wood__Wood_Nov2020_CVR.zip",
    ):
        assert not is_multi_year_cvr_bundle(single, max_election_year=2026), single

    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    bench_paths = write_benchmarks(tmp_path / "bench")
    cvr_p = in_dir / "bundle_cvr.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                # Legitimate single-year Wood OH 2020 sibling (smaller total votes).
                _cvr_row(
                    source_r2_key=(
                        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
                        "pre2024__wood__Wood_Nov2020_CVR.zip"
                    ),
                    source_sha256="8" * 64,
                    source_trust="unverified_third_party_mirror",
                    election_label="2020 General",
                    contest_name="President and Vice President",
                    votes=67600,
                ),
                # Larger multi-year bundle for the same county/year: MUST NOT kill single-year!
                _cvr_row(
                    source_r2_key=(
                        "raw/fetched-tier-bc/votedatabase_cvr_mirror/oh/"
                        "pre2024__wood__Wood_Nov2020_Nov2021_May2022_CVR.zip"
                    ),
                    source_sha256="9" * 64,
                    source_trust="unverified_third_party_mirror",
                    election_label="2020 General",
                    contest_name="President and Vice President",
                    votes=180000,
                ),
                # Non-presidential 2022 file where top contest is Governor (1000) but secondary
                # contest is U.S. President (400 >= 25% of top) -> impossible_presidential_year!
                _cvr_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2022_general_cvr.csv",
                    source_sha256="a" * 64,
                    election_label="2022 General",
                    contest_name="Governor",
                    votes=1000,
                ),
                _cvr_row(
                    source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2022_general_cvr.csv",
                    source_sha256="a" * 64,
                    election_label="2022 General",
                    contest_name="President and Vice President",
                    votes=400,
                ),
            ],
            schema=CVR_SCHEMA,
        ),
        cvr_p,
    )
    stage = tmp_path / "stage_bundle"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/bundle_cvr.parquet", cvr_p)],
        enr_files=[],
        pdf_summary_files=[],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
        max_election_year=2026,
    )
    excl = manifest["metrics"]["cvr_exclusions_by_reason"]
    assert excl["multi_year_cvr_bundle"] == 1
    assert excl["impossible_presidential_year"] == 1
    assert excl.get("dedup_stage2_cross_file", 0) == 0
    frows = pq.read_table(stage / CVR_FORENSICS_FILENAME).to_pylist()
    assert [(r["Year"], r["geo_code"], r["top_contest_ballots_evaluated"]) for r in frows] == [
        (2020, "39173", 67600.0)
    ]
