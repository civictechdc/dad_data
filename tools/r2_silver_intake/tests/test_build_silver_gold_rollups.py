"""Tests for Silver-to-Gold DuckDB rollup CLI and all 10 fail-closed gates."""

from __future__ import annotations

from functools import partial
import json
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from silver_gold_benchmarks import write_benchmarks

from r2_silver_intake.cli import build_silver_gold_rollups as mod
from r2_silver_intake.cli.silver_gold_rollup_enr_cov import (
    _build_coverage_rollup,
    _build_enr_rollup,
    _build_pdf_summary_agg,
)
from r2_silver_intake.cli.silver_gold_rollup_schemas import _TRUST_TO_LANE
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA as CVR_SCHEMA
from r2_silver_intake.intake.adapters import ELECTION_RESULTS_ARROW_SCHEMA as ENR_SCHEMA
from r2_silver_intake.intake.adapters import PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA as PDF_SUMMARY_SCHEMA
from r2_silver_intake.intake.gold_bridge import VALID_SOURCE_TRUST_VALUES

PrecinctPair = tuple[int | None, int | None]


def _cvr_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "vendor_format": "ess_cvr_csv",
        "source_r2_key": "raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_cvr.csv.gz",
        "source_sha256": "a" * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": True,
        "jurisdiction_name": "Eaton County, MI",
        "election_label": "2024 General Election",
        "precinct_name": "P001",
        "ballot_type": "Election Day",
        "contest_name": "President",
        "selection_name": "Candidate A",
        "party": "DEM",
        "is_overvote": False,
        "is_undervote": False,
        "is_writein": False,
        "votes": 100,
    }
    base.update(overrides)
    return base


def _enr_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "vendor": "enhanced_voting",
        "source_r2_key": (
            "raw/fetched-tier-bc/tier11_highroi_ev/orange-county-ny_GE2026_export.json.gz"
        ),
        "source_sha256": "b" * 64,
        "source_trust": "official_or_primary",
        "election_name": "2026 General Election",
        "election_date": "2026-11-03",
        "state_abbr": "NY",
        "jurisdiction_name": "Orange County",
        "precinct_name": "",
        "contest_id": "1",
        "contest_name": "Governor",
        "contest_type": "Candidate",
        "vote_for": 1,
        "choice_id": "c1",
        "choice_name": "Jane Doe",
        "party": "Democratic",
        "vote_type": "Election Day",
        "votes": 1000,
        "precincts_participating": 100,
        "precincts_reported": 100,
        "vendor_total_votes": None,
        "is_virtual_precinct": False,
        "jurisdiction_level": "county",
        "is_summary": False,
    }
    base.update(overrides)
    return base


def _pdf_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_r2_key": "raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_audit_report.pdf",
        "source_sha256": "c" * 64,
        "source_group": "tier4_serp_mi",
        "source_trust": "official_or_primary",
        "doc_category": "post_election_audit",
        "page_count": 4,
        "extracted_pages": 4,
        "mean_chars_per_page": 500.0,
        "needs_ocr": False,
        "pii_flagged": False,
        "detected_years_json": "[2024]",
        "table_rows_extracted": 2,
        "title_preview": "Eaton County 2024 General Election Audit",
        "extractor_tool": "pdftotext",
    }
    base.update(overrides)
    return base


def _build_synthetic_fixture(
    tmp_path: Path,
) -> tuple[list[tuple[str, Path]], list[Path], list[Path], dict[str, Path]]:
    in_dir = tmp_path / "inputs"
    in_dir.mkdir(parents=True, exist_ok=True)
    bench_paths = write_benchmarks(tmp_path / "benchmarks")

    cvr_rows = [
        # 1. Official MI Eaton (26045): benchmark=1000 (600+400 fanout test), top=1000 (strict 1%).
        #    Tests k>=11 + 2D complementary suppression (Provisional=5 suppresses Mail=300).
        #    And multi-seat contest isolation ("School Board (Vote for 3)" has 2500 ballots).
        _cvr_row(ballot_type="Election Day", selection_name="Cand A", votes=650),
        _cvr_row(ballot_type="Absentee Mail", selection_name="Cand B", votes=290),
        _cvr_row(
            ballot_type="Absentee Mail", selection_name="UNDERVOTE", is_undervote=True, votes=25
        ),
        _cvr_row(ballot_type="Election Day", selection_name="OVERVOTE", is_overvote=True, votes=10),
        _cvr_row(ballot_type="Election Day", selection_name="Write-in", is_writein=True, votes=20),
        _cvr_row(ballot_type="Provisional", selection_name="Cand A", votes=5),
        _cvr_row(
            contest_name="School Board (Vote for 3)",
            selection_name="SB Cand",
            votes=2500,
        ),
        # 2. Mirror CO Boulder (08013): must land in third_party_mirror lane, reconciled=False!
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/co/2024__boulder__Boulder_2024G_CVR.csv.gz",
            source_sha256="1" * 64,
            source_trust="official_or_primary",  # stale upstream label MUST demote!
            reconciled_vs_official=True,
            jurisdiction_name="Boulder County, CO",
            contest_name="President",
            selection_name="Cand A",
            votes=995,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/votedatabase_cvr_mirror/co/2024__boulder__Boulder_2024G_CVR.csv.gz",
            source_sha256="1" * 64,
            source_trust="official_or_primary",
            reconciled_vs_official=True,
            jurisdiction_name="Boulder County, CO",
            contest_name="President",
            selection_name="Write-in",
            is_writein=True,
            votes=5,  # <11 -> writein_votes masked to NULL!
        ),
        # 3. Allegheny PA (42003): metadata-leak contest_name rows excluded; real contest kept.
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/allegheny_2020g__AlleghenyCVRPresident.csv.gz",
            source_sha256="2" * 64,
            source_trust="unverified_third_party_mirror",
            reconciled_vs_official=False,
            jurisdiction_name="Allegheny County, PA",
            election_label="2020 General",
            contest_name="party",
            selection_name="Nonpartisan",
            votes=5000,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/cvr_mirror/allegheny_2020g__AlleghenyCVRPresident.csv.gz",
            source_sha256="2" * 64,
            source_trust="unverified_third_party_mirror",
            reconciled_vs_official=False,
            jurisdiction_name="Allegheny County, PA",
            election_label="2020 General",
            contest_name="President",
            selection_name="Cand A",
            votes=1000,
        ),
        # 4. Mercer NJ (34021): clearballot_csv candidate_selections_only -> all residual cols NULL.
        _cvr_row(
            vendor_format="clearballot_csv",
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_mercer_2024g_cvr.csv.gz",
            source_sha256="3" * 64,
            source_trust="official_or_primary",
            reconciled_vs_official=True,
            jurisdiction_name="Mercer County, NJ",
            contest_name="President",
            selection_name="Cand A",
            votes=1000,
        ),
        # 5. Dallas TX 2024G partial shard (missing part 1): partial_cvr -> rates NULL!
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/h1_promoted/tx/dallas_2024_nov_gen_part2.xlsx",
            source_sha256="4" * 64,
            source_trust="official_or_primary",
            jurisdiction_name="Dallas County, TX",
            contest_name="President",
            selection_name="Cand A",
            votes=800,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/h1_promoted/tx/dallas_2024_nov_gen_part2.xlsx",
            source_sha256="4" * 64,
            source_trust="official_or_primary",
            jurisdiction_name="Dallas County, TX",
            contest_name="President",
            selection_name="UNDERVOTE",
            is_undervote=True,
            votes=20,
        ),
        # 6b. Multi-county GA zip (one source_r2_key split by election_label) + "(Vote For=2)".
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ga_cvr_forensics/2024-11-05-general.zip",
            source_sha256="a" * 63 + "1",
            jurisdiction_name="GA",
            election_label="Appling 2024 11 05 Gen",
            contest_name="President (Vote For=1)",
            selection_name="Cand A",
            votes=500,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ga_cvr_forensics/2024-11-05-general.zip",
            source_sha256="a" * 63 + "1",
            jurisdiction_name="GA",
            election_label="Appling 2024 11 05 Gen",
            contest_name="Soil and Water (Vote For=2)",
            selection_name="Cand B",
            votes=950,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ga_cvr_forensics/2024-11-05-general.zip",
            source_sha256="a" * 63 + "1",
            jurisdiction_name="GA",
            election_label="Bacon 2024 11 05 Gen",
            contest_name="President (Vote For=1)",
            selection_name="Cand A",
            votes=200,
        ),
        # 6. Undercount < 0.95 (GA Fulton 13121: 800/1000 = 0.80 -> undercount_partial_masked).
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ga_cvr_forensics/fulton_2024g_cvr.csv.gz",
            source_sha256="5" * 64,
            jurisdiction_name="Fulton County, GA",
            contest_name="President",
            selection_name="Cand A",
            votes=780,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ga_cvr_forensics/fulton_2024g_cvr.csv.gz",
            source_sha256="5" * 64,
            jurisdiction_name="Fulton County, GA",
            contest_name="President",
            selection_name="UNDERVOTE",
            is_undervote=True,
            votes=20,
        ),
        # 7. Overcount > 1.05 (NV Clark 32003: 1200/1000 = 1.20 -> overcount_quarantined).
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier2_nv/nv_clark_2024g_cvr.csv.gz",
            source_sha256="6" * 64,
            jurisdiction_name="Clark County, NV",
            contest_name="President",
            selection_name="Cand A",
            votes=1150,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier2_nv/nv_clark_2024g_cvr.csv.gz",
            source_sha256="6" * 64,
            jurisdiction_name="Clark County, NV",
            contest_name="President",
            selection_name="UNDERVOTE",
            is_undervote=True,
            votes=50,
        ),
        # 8. RCV AK Statewide (STATE:AK): rank 1 kept (300), rank 2 dropped, exhaustion excluded.
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ak/ak_cvr_rcv_summary/CVR_Export_20241130.zip",
            source_sha256="7" * 64,
            jurisdiction_name="Alaska",
            ballot_type="RCV_Rank_1",
            contest_name="US House",
            selection_name="Cand A",
            votes=280,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ak/ak_cvr_rcv_summary/CVR_Export_20241130.zip",
            source_sha256="7" * 64,
            jurisdiction_name="Alaska",
            ballot_type="RCV_Rank_1",
            contest_name="US House",
            selection_name="Exhausted",
            is_undervote=True,
            votes=20,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/ak/ak_cvr_rcv_summary/CVR_Export_20241130.zip",
            source_sha256="7" * 64,
            jurisdiction_name="Alaska",
            ballot_type="RCV_Rank_2",
            contest_name="US House",
            selection_name="Cand B",
            votes=999,
        ),
        # 9. Combined residual only + benchmark-relative multi-seat contest (OH Franklin 39049).
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_oh/oh_franklin_2024g_cvr.csv.gz",
            source_sha256="8" * 64,
            jurisdiction_name="Franklin County, OH",
            contest_name="Governor",
            selection_name="Cand A",
            votes=980,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_oh/oh_franklin_2024g_cvr.csv.gz",
            source_sha256="8" * 64,
            jurisdiction_name="Franklin County, OH",
            contest_name="Governor",
            selection_name="Under/Over residual",
            votes=20,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_oh/oh_franklin_2024g_cvr.csv.gz",
            source_sha256="8" * 64,
            jurisdiction_name="Franklin County, OH",
            contest_name="City Council At Large",  # NO "vote for N" label, 3x benchmark!
            selection_name="Council Cand",
            votes=3000,
        ),
        # 10. Small total (<100) county (WI Dane 55025): ballots_cast kept, ballot_share NULL!
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_wi/wi_dane_2024g_cvr.csv.gz",
            source_sha256="9" * 64,
            jurisdiction_name="Dane County, WI",
            ballot_type="Early Voting",
            contest_name="President",
            selection_name="Cand A",
            votes=30,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_wi/wi_dane_2024g_cvr.csv.gz",
            source_sha256="9" * 64,
            jurisdiction_name="Dane County, WI",
            ballot_type="Election Day",
            contest_name="President",
            selection_name="Cand B",
            votes=40,
        ),
    ]
    cvr_p = in_dir / "synthetic_cvr.parquet"
    pq.write_table(pa.Table.from_pylist(cvr_rows, schema=CVR_SCHEMA), cvr_p)

    # ENR File 1: Orange NY fusion lines + Shelby TN split modes + summary row + redundant TOTAL.
    enr_rows_1 = [
        _enr_row(
            choice_name="Alice Fusion", party="Democratic", vote_type="Election Day", votes=400
        ),
        _enr_row(
            choice_name="Alice Fusion", party="Democratic", vote_type="Early Voting", votes=200
        ),
        _enr_row(
            choice_name="Alice Fusion", party="Democratic", vote_type="TOTAL", votes=600
        ),  # drop!
        _enr_row(
            choice_name="Alice Fusion", party="Working Families", vote_type="Election Day", votes=50
        ),
        _enr_row(
            choice_name="Alice Fusion", party="Working Families", vote_type="Early Voting", votes=25
        ),
        _enr_row(
            choice_name="Solo NoSplit", party="Independent", vote_type="TOTAL", votes=300
        ),  # keep as all_modes_unsplit!
        # A complete contest must not hide a second one reporting just 40 of 100 precincts.
        _enr_row(vote_type="Mail", source_trust="civic_or_academic_reference"),
        _enr_row(
            contest_name="Treasurer",
            vote_type="Mail",
            source_trust="civic_or_academic_reference",
            precincts_reported=40,
        ),
        _enr_row(is_summary=True, votes=999999),  # MUST drop!
        _enr_row(
            source_r2_key="raw/fetched-tier-bc/tier11_highroi_ev/shelby-county-tn_2026g_export.json.gz",
            state_abbr="TN",
            jurisdiction_name="Shelby County",
            choice_name="Bob",
            party="REP",
            vote_type="Election Day",
            votes=500,
            precincts_participating=0,
            precincts_reported=0,
        ),
    ]
    # ENR File 2: overlapping duplicate for Shelby TN + cross-file TOTAL colliding with split mode.
    enr_rows_2 = [
        _enr_row(
            source_r2_key="raw/fetched-tier-bc/tier17_github_tally_ncs3/tn_shelby_2026g_export.json.gz",
            state_abbr="TN",
            jurisdiction_name="Shelby County",
            choice_name="Bob",
            party="REP",
            vote_type="Election Day",
            votes=500,
            precincts_participating=0,
            precincts_reported=0,
        ),
        _enr_row(
            source_r2_key="raw/fetched-tier-bc/tier11_highroi_ev/orange-alt_GE2026.json.gz",
            choice_name="Alice Fusion",
            party="Democratic",
            vote_type="TOTAL",
            votes=600,  # MUST drop because File 1 has split modes!
        ),
    ]
    enr_p1 = in_dir / "enr_1.parquet"
    enr_p2 = in_dir / "enr_2.parquet"
    pq.write_table(pa.Table.from_pylist(enr_rows_1, schema=ENR_SCHEMA), enr_p1)
    pq.write_table(pa.Table.from_pylist(enr_rows_2, schema=ENR_SCHEMA), enr_p2)

    pdf_rows = [
        _pdf_row(),
        # Duplicate by source_sha256 -> MUST dedup to 1!
        _pdf_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_audit_copy.pdf",
            source_sha256="c" * 64,
        ),
        # Nationscape PDF mislabeled official_or_primary -> MUST exclude!
        _pdf_row(
            source_r2_key="raw/fetched-tier-bc/p2/5b_policy_surveys_dv/democracy_fund_voter_study_group/ns2020.pdf",
            source_sha256="d" * 64,
            source_group="democracy_fund_voter_study_group",
            source_trust="official_or_primary",
        ),
        # A canvass PDF whose path also says "audit" still counts only once.
        _pdf_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_audit_canvass.pdf",
            source_sha256="e" * 64,
            doc_category="canvass_or_reconciliation",
        ),
    ]
    pdf_p = in_dir / "test_pdf_summary.parquet"
    pq.write_table(pa.Table.from_pylist(pdf_rows, schema=PDF_SUMMARY_SCHEMA), pdf_p)

    return (
        [("silver/v1/cvr_canonical/synthetic_cvr.parquet", cvr_p)],
        [enr_p1, enr_p2],
        [pdf_p],
        bench_paths,
    )


def _county_rollup(tmp_path: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    path = tmp_path / "county.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=CVR_SCHEMA), path)
    stage = tmp_path / "stage"
    mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/county.parquet", path)],
        enr_files=[],
        pdf_summary_files=[],
        benchmark_paths=write_benchmarks(tmp_path / "benchmarks"),
        mirror_stage_dir=stage,
        canary_targets=True,
    )
    (county,) = pq.read_table(stage / mod.CVR_FORENSICS_FILENAME).to_pylist()
    return county


@pytest.mark.parametrize(
    ("contest", "evaluations"),
    [("School Board (Vote for 3)", 900), ("Mayor", 2000)],
    ids=["multi-seat-below-sheet-count", "untagged-rcv-double-sheet-count"],
)
def test_single_winner_residuals_exclude_extra_slots_and_ranks(
    tmp_path: Path, contest: str, evaluations: int
) -> None:
    # No official benchmark. Three 1,000-ballot contests establish the sheet count.
    row = partial(
        _cvr_row,
        source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
        jurisdiction_name="Camden County, NJ",
    )
    county = _county_rollup(
        tmp_path,
        [
            row(votes=940),
            row(selection_name="UNDERVOTE", is_undervote=True, votes=60),
            row(contest_name="Senator", votes=1000),
            row(contest_name="Governor", votes=1000),
            row(contest_name="Ward Clerk", votes=375),
            row(contest_name="Ward Clerk", selection_name="OVERVOTE", is_overvote=True, votes=25),
            row(contest_name=contest, votes=evaluations - 500),
            row(contest_name=contest, selection_name="UNDERVOTE", is_undervote=True, votes=450),
            row(contest_name=contest, selection_name="OVERVOTE", is_overvote=True, votes=50),
        ],
    )
    assert county["official_benchmark_votes"] is None
    assert county["n_contests"] == 5
    assert county["top_contest_name"] == "President"
    assert county["all_contests_ballot_evaluations"] == 3400
    assert county["all_contests_undervotes"] == 60
    assert county["all_contests_overvotes"] == 25
    assert county["all_contests_residual_votes"] == 85
    assert county["all_contests_residual_vote_rate"] == pytest.approx(85 / 3400)


@pytest.mark.parametrize(("contest", "count"), [("Council (Vote for 2)", 1000), ("Mayor", 2000)])
def test_no_eligible_contests_preserves_turnout_check_only(
    tmp_path: Path, contest: str, count: int
) -> None:
    # The turnout check prefers an unlabeled contest or, when all are multi-seat,
    # the count within the 1,000-ballot benchmark. Neither fallback enters the totals.
    county = _county_rollup(
        tmp_path,
        [
            _cvr_row(contest_name="School Board (Vote for 3)", votes=3000),
            _cvr_row(contest_name=contest, votes=count - 300),
            _cvr_row(
                contest_name=contest, selection_name="UNDERVOTE", is_undervote=True, votes=300
            ),
        ],
    )
    assert county["n_contests"] == 2
    assert county["top_contest_name"] == contest
    assert county["top_contest_ballots_evaluated"] == count
    assert county["all_contests_ballot_evaluations"] == 0
    assert county["all_contests_residual_vote_rate"] is None


def test_end_to_end_synthetic_and_determinism(tmp_path: Path) -> None:
    cvr_files, enr_files, pdf_files, bench_paths = _build_synthetic_fixture(tmp_path)
    stage_a = tmp_path / "stage_a"
    stage_b = tmp_path / "stage_b"
    input_keys = [
        "silver/v1/cvr_canonical/synthetic_cvr.parquet",
        "silver/v1/enr/enr_1.parquet",
        "silver/v1/enr/enr_2.parquet",
        "silver/v1/pdf_reports/test_pdf_summary.parquet",
    ]
    m_a = mod.build_rollups_from_local_files(
        cvr_files=cvr_files,
        enr_files=enr_files,
        pdf_summary_files=pdf_files,
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage_a,
        canary_targets=True,
        input_silver_r2_keys=input_keys,
    )
    m_b = mod.build_rollups_from_local_files(
        cvr_files=cvr_files,
        enr_files=enr_files,
        pdf_summary_files=pdf_files,
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage_b,
        canary_targets=True,
        input_silver_r2_keys=input_keys,
    )

    assert len(m_a["gates_report"]) == 10
    assert all(g["passed"] for g in m_a["gates_report"].values())
    # Bit-identical SHA-256 across repeated runs.
    for art_a, art_b in zip(m_a["artifacts"], m_b["artifacts"], strict=True):
        assert art_a["sha256"] == art_b["sha256"]
        assert mod.MIRROR_KEY_RE.match(art_a["mirror_key"])

    # Check forensics rows.
    frows = {
        (r["geo_code"], r["trust_lane"]): r
        for r in pq.read_table(stage_a / mod.CVR_FORENSICS_FILENAME).to_pylist()
    }
    mi = frows[("26045", "official")]
    assert mi["official_benchmark_votes"] == 1000.0  # 600 + 400 pre-aggregated, zero fanout!
    assert mi["top_contest_name"] == "President"  # isolated from School Board (Vote for 3)
    assert mi["all_contests_ballot_evaluations"] == 1000
    assert mi["all_contests_residual_vote_rate"] == pytest.approx(35 / 1000)
    assert mi["reconciliation_grade"] == "reconciled_strict_1pct"
    assert mi["reconciled_vs_official"] is True
    assert mi["writein_votes"] == 20.0

    co = frows[("08013", "third_party_mirror")]
    assert co["source_trust"] == "unverified_third_party_mirror"
    assert co["reconciled_vs_official"] is False
    assert co["writein_votes"] is None  # 5 < 11 masked!

    pa_row = frows[("42003", "third_party_mirror")]
    assert pa_row["residual_reporting_mode"] == "candidate_selections_only"
    assert pa_row["top_contest_residual_votes"] is None
    assert pa_row["all_contests_undervotes"] is None
    assert pa_row["all_contests_residual_vote_rate"] is None

    nj = frows[("34021", "official")]
    assert nj["residual_reporting_mode"] == "candidate_selections_only"
    assert nj["all_contests_residual_votes"] is None

    tx = frows[("48113", "official")]
    assert tx["partial_cvr_coverage"] is True
    assert tx["reconciliation_grade"] == "partial_cvr"
    assert tx["top_contest_residual_vote_rate"] is None
    assert tx["all_contests_residual_vote_rate"] is None
    assert tx["reconciled_vs_official"] is False

    assert pa_row["top_contest_name"] == "President"  # metadata 'party' row excluded!
    assert m_a["metrics"]["metadata_contest_rows_excluded"] == 1
    assert ("13001", "official") in frows  # GA Appling split from single zip!
    assert ("13005", "official") in frows  # GA Bacon split from single zip!
    ga_appling = frows[("13001", "official")]
    assert ga_appling["top_contest_name"] == "President (Vote For=1)"
    assert ga_appling["reconciliation_grade"] == "reconciled_strict_1pct"

    ga = frows[("13121", "official")]
    assert ga["reconciliation_grade"] == "undercount_partial_masked"
    assert ga["top_contest_residual_vote_rate"] is None
    assert ga["reconciled_vs_official"] is False

    nv = frows[("32003", "official")]
    assert nv["reconciliation_grade"] == "overcount_quarantined"
    assert nv["all_contests_ballot_evaluations"] == 0
    assert nv["top_contest_residual_votes"] is None
    assert nv["all_contests_undervotes"] is None
    assert nv["reconciled_vs_official"] is False

    ak = frows[("STATE:AK", "official")]
    assert ak["top_contest_ballots_evaluated"] == 300.0  # rank 2 (999) dropped!
    assert ak["all_contests_ballot_evaluations"] == 300
    assert ak["all_contests_undervotes"] == 0.0  # RCV exhaustion excluded from UV/OV!
    assert m_a["metrics"]["rcv_rank_non1_rows_excluded"] == 1

    oh = frows[("39049", "official")]
    assert oh["residual_reporting_mode"] == "combined_residual_only"
    assert oh["top_contest_name"] == "Governor"  # benchmark-relative multi-seat isolation!
    assert oh["all_contests_undervotes"] is None
    assert oh["all_contests_overvotes"] is None
    assert oh["all_contests_residual_votes"] == 20.0
    assert oh["all_contests_ballot_evaluations"] == 1000
    assert oh["all_contests_residual_vote_rate"] == pytest.approx(20 / 1000)

    # Check ballot-method 2D complementary suppression on MI (Provisional=5, Mail=315, ED=680).
    mrows = [
        r
        for r in pq.read_table(stage_a / mod.CVR_BALLOT_METHOD_FILENAME).to_pylist()
        if r["geo_code"] == "26045"
    ]
    by_method = {r["voting_method_group"]: r for r in mrows}
    assert by_method["provisional"]["is_suppressed"] is True
    assert by_method["provisional"]["suppression_reason"] == "k11_small_cell"
    assert by_method["mail_absentee"]["is_suppressed"] is True
    assert by_method["mail_absentee"]["suppression_reason"] == "k11_complement"
    assert by_method["in_person_ed"]["is_suppressed"] is False

    # Check total < 100 rate suppression on WI Dane (70 total).
    wi_rows = [
        r
        for r in pq.read_table(stage_a / mod.CVR_BALLOT_METHOD_FILENAME).to_pylist()
        if r["geo_code"] == "55025"
    ]
    assert wi_rows
    for r in wi_rows:
        assert r["ballots_cast"] is not None
        assert r["ballot_share"] is None
        assert r["suppression_reason"] == "rate_total_lt_100"

    # Check ENR fusion preservation, conditional TOTAL, dedup, and precinct reporting.
    erows = pq.read_table(stage_a / mod.ENR_BALLOT_MODE_FILENAME).to_pylist()
    assert m_a["gates_report"]["gate_03_trust_and_non_pooling"]["passed"]
    [civic] = [r for r in erows if r["source_trust"] == "civic_or_academic_reference"]
    assert civic["n_contests"] == 2
    assert civic["is_certified_complete"] is False
    assert (civic["precincts_participating"], civic["precincts_reported"]) == (100, 40)
    ny_votes = {
        (r["vote_type_canonical"]): r["total_votes"] for r in erows if r["State_Abbr"] == "NY"
    }
    assert ny_votes["in_person_ed"] == 450  # 400 DEM + 50 WF preserved!
    assert ny_votes["early_in_person"] == 225  # 200 DEM + 25 WF preserved!
    assert ny_votes["all_modes_unsplit"] == 300  # Solo NoSplit TOTAL preserved!
    tn_rows = [r for r in erows if r["State_Abbr"] == "TN"]
    assert len(tn_rows) == 1
    assert tn_rows[0]["total_votes"] == 500  # deduped across enr_1 & enr_2!
    assert tn_rows[0]["is_certified_complete"] is False  # precincts_participating=0!

    # Check coverage rollup & Nationscape/PDF dedup.
    crows = {
        (r["Year"], r["State_Abbr"], r["geo_code"]): r
        for r in pq.read_table(stage_a / mod.COVERAGE_FILENAME).to_pylist()
    }
    assert crows[(2026, "NY", "36071")]["enr_is_certified_complete"] is False
    mi_cov = crows[(2024, "MI", "26045")]
    assert mi_cov["has_official_cvr"] is True
    assert mi_cov["official_pdf_doc_count"] == 2  # audit deduped + canvass!
    assert mi_cov["official_audit_pdf_count"] == 1
    assert mi_cov["official_canvass_pdf_count"] == 1
    assert m_a["metrics"]["nationscape_rows_excluded"] == 1
    assert m_a["metrics"]["pdf_dups_removed"] == 1


@pytest.mark.parametrize(
    ("contests", "expected"),
    [
        ([(100, 95), (100, 40), (50, 5)], (100, 40)),
        ([(100, 100), (0, 0)], (0, 0)),
        ([(100, 100), (None, None)], (None, None)),
    ],
)
def test_incomplete_contest_keeps_its_precinct_pair(
    tmp_path: Path, contests: list[PrecinctPair], expected: PrecinctPair
) -> None:
    path = tmp_path / "results.parquet"
    rows = [
        _enr_row(contest_name=f"Race {i}", precincts_participating=total, precincts_reported=count)
        for i, (total, count) in enumerate(contests)
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=ENR_SCHEMA), path)
    with duckdb.connect() as con:
        table, _ = _build_enr_rollup(con, [path])
    [row] = table.to_pylist()
    assert row["n_contests"] == len(contests)
    assert row["is_certified_complete"] is False
    assert (row["precincts_participating"], row["precincts_reported"]) == expected


@pytest.mark.parametrize("category", ["official_election_pdf", ""])
def test_ambiguous_pdf_path_counts_once_without_a_category(tmp_path: Path, category: str) -> None:
    path = tmp_path / "reports_summary.parquet"
    pdf = _pdf_row(
        source_r2_key="raw/fetched-tier-bc/tier4_serp_mi/mi_eaton_2024g_audit_canvass.pdf",
        doc_category=category,
    )
    pq.write_table(pa.Table.from_pylist([pdf], schema=PDF_SUMMARY_SCHEMA), path)
    with duckdb.connect() as con:
        [row], _ = _build_pdf_summary_agg(con, [path])
    audits, canvasses = row["official_audit_pdf_count"], row["official_canvass_pdf_count"]
    assert audits == 1
    assert audits + canvasses == row["official_pdf_doc_count"] == 1


def test_coverage_classifies_every_cvr_lane_and_refuses_unknowns() -> None:
    assert _TRUST_TO_LANE.keys() == VALID_SOURCE_TRUST_VALUES
    assert _TRUST_TO_LANE["civic_or_academic_reference"] == "civic_reference"
    empty_enr = pa.Table.from_pylist([], schema=mod.ENR_BALLOT_MODE_SCHEMA)

    def coverage(trust: str, lane: str) -> dict[str, Any]:
        row = {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": "26045",
            "election_type": "general",
            "source_trust": trust,
            "trust_lane": lane,
            "residual_reporting_mode": "separable_explicit",
            "reconciliation_grade": "unbenchmarked",
        }
        cvr = pa.Table.from_pylist([row], schema=mod.CVR_FORENSICS_SCHEMA)
        [result] = _build_coverage_rollup(cvr, empty_enr, []).to_pylist()
        return result

    for trust, lane in _TRUST_TO_LANE.items():
        row = coverage(trust, lane)
        assert row["cvr_residual_reporting_mode"] == "separable_explicit"
        assert row["has_official_cvr"] is (lane == "official")
        assert row["has_mirror_cvr"] is (lane in {"civic_reference", "third_party_mirror"})
        assert row["has_official_cvr"] or row["has_mirror_cvr"]
    with pytest.raises(ValueError, match="trust_lane.*unexpected"):
        coverage("official_or_primary", "unexpected")


def _rewrite_manifest_entry(
    stage_dir: Path, manifest: dict[str, Any], tname: str, table: pa.Table
) -> None:
    fname = next(fn for tn, fn, _, _ in mod.TABLE_SPECS if tn == tname)
    out = stage_dir / fname
    pq.write_table(table, out)
    sha_hex, md5_hex, size_bytes = mod.sha256_and_md5_file(out)
    for ent in manifest["artifacts"]:
        if ent["table_name"] == tname:
            ent["sha256"] = sha_hex
            ent["md5"] = md5_hex
            ent["size_bytes"] = size_bytes
            ent["row_count"] = int(table.num_rows)
            ent["mirror_key"] = f"raw/dad_data_mirrors/{sha_hex}/{fname}"


@pytest.mark.parametrize(
    ("expected_gate", "mutator"),
    [
        ("gate_01_schema_and_pks", "null_pk"),
        ("gate_01_schema_and_pks", "dup_pk"),
        ("gate_01_schema_and_pks", "bad_col"),
        ("gate_02_size_and_leak_guard", "leak_token"),
        ("gate_02_size_and_leak_guard", "oversize"),
        ("gate_03_trust_and_non_pooling", "mirror_reconciled"),
        ("gate_03_trust_and_non_pooling", "bad_trust"),
        ("gate_03_trust_and_non_pooling", "bad_enr_trust"),
        ("gate_04_no_fake_zero_residual", "fake_zero_residual"),
        ("gate_04_no_fake_zero_residual", "combined_uv"),
        ("gate_05_rcv_conservation_and_multiseat", "rcv_mismatch"),
        ("gate_05_rcv_conservation_and_multiseat", "multiseat"),
        ("gate_06_k11_and_complementary_suppression", "single_suppressed"),
        ("gate_06_k11_and_complementary_suppression", "unmasked_k11"),
        ("gate_06_k11_and_complementary_suppression", "share_lt_100"),
        ("gate_06_k11_and_complementary_suppression", "unmasked_writein"),
        ("gate_07_reconciliation_and_no_eavs_fanout", "partial_rate_leak"),
        ("gate_07_reconciliation_and_no_eavs_fanout", "overcount_count_leak"),
        ("gate_07_reconciliation_and_no_eavs_fanout", "eavs_dup"),
        ("gate_08_enr_no_double_count_and_cert", "enr_summary"),
        ("gate_08_enr_no_double_count_and_cert", "enr_coexist_total"),
        ("gate_08_enr_no_double_count_and_cert", "enr_bad_cert"),
        ("gate_09_private_enclave_and_nationscape_exclusion", "private_key"),
        ("gate_09_private_enclave_and_nationscape_exclusion", "tables_parquet"),
        ("gate_09_private_enclave_and_nationscape_exclusion", "nationscape_leak"),
        ("gate_10_determinism_and_mirror_key_re", "bad_mirror_key"),
        ("gate_10_determinism_and_mirror_key_re", "hash_mismatch"),
        ("gate_10_determinism_and_mirror_key_re", "determinism_mismatch"),
    ],
)
def test_all_10_gates_fail_closed(
    tmp_path: Path,
    expected_gate: str,
    mutator: str,
) -> None:
    cvr_files, enr_files, pdf_files, bench_paths = _build_synthetic_fixture(tmp_path)
    stage = tmp_path / "stage"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=cvr_files,
        enr_files=enr_files,
        pdf_summary_files=pdf_files,
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
    )
    metrics = json.loads(json.dumps(manifest["metrics"]))
    ftbl = pq.read_table(stage / mod.CVR_FORENSICS_FILENAME)
    mtbl = pq.read_table(stage / mod.CVR_BALLOT_METHOD_FILENAME)
    etbl = pq.read_table(stage / mod.ENR_BALLOT_MODE_FILENAME)

    def rewrite_rows(name: str, rows: list[dict[str, Any]]) -> None:
        schema = next(schema for tn, _, schema, _ in mod.TABLE_SPECS if tn == name)
        _rewrite_manifest_entry(stage, manifest, name, pa.Table.from_pylist(rows, schema=schema))

    if mutator == "null_pk":
        rows = ftbl.to_pylist()
        rows[0]["geo_code"] = None
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "dup_pk":
        rows = ftbl.to_pylist()
        rows.append(dict(rows[0]))
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "bad_col":
        extra = ftbl.append_column("eavs_leak", pa.array([0] * ftbl.num_rows))
        _rewrite_manifest_entry(stage, manifest, mod.CVR_FORENSICS_TABLE, extra)
    elif mutator == "leak_token":
        rows = ftbl.to_pylist()
        rows[0]["partial_reason"] = "/" + "Users" + "/alice/secret"
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "mirror_reconciled":
        rows = ftbl.to_pylist()
        for r in rows:
            if r["source_trust"] == "unverified_third_party_mirror":
                r["reconciled_vs_official"] = True
                break
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "bad_trust":
        rows = ftbl.to_pylist()
        rows[0]["source_trust"] = "academic_or_research"
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "bad_enr_trust":
        rows = etbl.to_pylist()
        rows[0]["source_trust"] = "unknown"
        rewrite_rows(mod.ENR_BALLOT_MODE_TABLE, rows)
    elif mutator == "fake_zero_residual":
        rows = ftbl.to_pylist()
        for r in rows:
            if r["residual_reporting_mode"] == "candidate_selections_only":
                r["top_contest_residual_vote_rate"] = 0.0
                break
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "combined_uv":
        rows = ftbl.to_pylist()
        for r in rows:
            if r["residual_reporting_mode"] == "combined_residual_only":
                r["all_contests_undervotes"] = 0.0
                break
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "rcv_mismatch":
        metrics["rcv_rank1_retained_votes"] = int(metrics["rcv_rank1_raw_votes"]) + 1
    elif mutator == "multiseat":
        metrics["multiseat_violations"] = 1
    elif mutator == "single_suppressed":
        rows = mtbl.to_pylist()
        for r in rows:
            if r["geo_code"] == "26045" and r["voting_method_group"] == "mail_absentee":
                r["is_suppressed"] = False
                r["ballots_cast"] = 315
        rewrite_rows(mod.CVR_BALLOT_METHOD_TABLE, rows)
    elif mutator == "unmasked_k11":
        rows = mtbl.to_pylist()
        for r in rows:
            if r["geo_code"] == "26045" and r["voting_method_group"] == "provisional":
                r["is_suppressed"] = False
                r["ballots_cast"] = 5
        rewrite_rows(mod.CVR_BALLOT_METHOD_TABLE, rows)
    elif mutator == "share_lt_100":
        rows = mtbl.to_pylist()
        for r in rows:
            if r["geo_code"] == "55025":
                r["ballot_share"] = 0.5
                break
        rewrite_rows(mod.CVR_BALLOT_METHOD_TABLE, rows)
    elif mutator == "unmasked_writein":
        rows = ftbl.to_pylist()
        rows[0]["writein_votes"] = 3.0
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "partial_rate_leak":
        rows = ftbl.to_pylist()
        for r in rows:
            if r["reconciliation_grade"] == "partial_cvr":
                r["top_contest_residual_vote_rate"] = 0.02
                break
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "overcount_count_leak":
        rows = ftbl.to_pylist()
        for r in rows:
            if r["reconciliation_grade"] == "overcount_quarantined":
                r["all_contests_undervotes"] = 10.0
                break
        rewrite_rows(mod.CVR_FORENSICS_TABLE, rows)
    elif mutator == "eavs_dup":
        metrics["benchmarks"]["eavs_county_dups"] = 1
    elif mutator == "enr_summary":
        metrics["summary_rows_retained"] = 1
    elif mutator == "enr_coexist_total":
        metrics["coexisting_total_and_split_count"] = 1
    elif mutator == "enr_bad_cert":
        rows = etbl.to_pylist()
        for r in rows:
            if r["State_Abbr"] == "TN":
                r["is_certified_complete"] = True
                break
        rewrite_rows(mod.ENR_BALLOT_MODE_TABLE, rows)
    elif mutator == "private_key":
        metrics["input_silver_r2_keys"].append("silver_private/v1/secret.parquet")
    elif mutator == "tables_parquet":
        metrics["input_silver_r2_keys"].append("silver/v1/pdf_reports/arch_pdf_tables.parquet")
    elif mutator == "nationscape_leak":
        metrics["nationscape_rows_retained"] = 1
    elif mutator == "bad_mirror_key":
        manifest["artifacts"][0]["mirror_key"] = "silver/v1/derived/bad.parquet"
    elif mutator == "hash_mismatch":
        manifest["artifacts"][0]["sha256"] = "0" * 64
    elif mutator == "determinism_mismatch":
        metrics["determinism_mismatches"] = ["silver_coverage_rollup.parquet"]

    opts: dict[str, Any] = {"canary_targets": True}
    if mutator == "oversize":
        opts["max_canary_parquet_bytes"] = 10
    with pytest.raises(mod.RollupGateError) as exc_info:
        mod.validate_rollups_and_gates(stage, manifest, build_metrics=metrics, **opts)
    assert exc_info.value.gates_report[expected_gate]["passed"] is False


def test_select_catalog_artifacts_lineage_and_guards() -> None:
    catalog = {
        "release_ordinal": 3,
        "families": {
            "cvr_canonical": {
                "artifacts": [
                    {
                        "silver_r2_key": (
                            "silver/v1/cvr_canonical/tier22c_cvr_il_mi_pa_tn_pa.parquet"
                        ),
                        "raw_r2_keys": [],
                        "raw_r2_keys_truncated": True,
                    },
                    {
                        "silver_r2_key": "silver/v1/cvr_canonical/unrelated_county.parquet",
                        "raw_r2_keys": ["raw/unrelated/foo.csv"],
                        "raw_r2_keys_truncated": False,
                    },
                ]
            },
            "enr": {
                "artifacts": [
                    {
                        "silver_r2_key": "silver/v1/enr/election_results_canonical.parquet",
                        "raw_r2_keys": [],
                    }
                ]
            },
            "pdf_reports": {
                "artifacts": [
                    {
                        "silver_r2_key": "silver/v1/pdf_reports/arch_pdf_summary.parquet",
                        "raw_r2_keys": [],
                    },
                    {
                        "silver_r2_key": "silver/v1/pdf_reports/arch_pdf_tables.parquet",
                        "raw_r2_keys": [],
                    },
                ]
            },
        },
    }
    lineage = {
        "entries": {
            "silver/v1/cvr_canonical/tier22c_cvr_il_mi_pa_tn_pa.parquet": {
                "raw_r2_keys": ["raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/allegheny.csv.gz"]
            }
        }
    }
    sel = mod.select_catalog_artifacts(catalog, lineage, canary_targets=True)
    assert [a["silver_r2_key"] for a in sel["cvr_canonical"]] == [
        "silver/v1/cvr_canonical/tier22c_cvr_il_mi_pa_tn_pa.parquet"
    ]
    assert sel["cvr_canonical"][0]["hydrated_raw_r2_keys"] == [
        "raw/fetched-tier-bc/tier22c_cvr_il_mi_pa_tn/pa/allegheny.csv.gz"
    ]
    assert [a["silver_r2_key"] for a in sel["pdf_reports"]] == [
        "silver/v1/pdf_reports/arch_pdf_summary.parquet"
    ]

    with pytest.raises(ValueError, match="release_ordinal"):
        mod.select_catalog_artifacts({"release_ordinal": 2, "families": {}}, {"entries": {}})

    bad_cat = {
        "release_ordinal": 3,
        "families": {
            "cvr_canonical": {"artifacts": [{"silver_r2_key": "silver_private/v1/x.parquet"}]}
        },
    }
    with pytest.raises(ValueError, match="private-enclave"):
        mod.select_catalog_artifacts(bad_cat, {"entries": {}})

    with pytest.raises(ValueError, match="missing from silver_lineage"):
        mod.select_catalog_artifacts(catalog, {"entries": {}}, canary_targets=True)


def test_ensure_benchmarks_downloads_verifies_and_caches(tmp_path: Path) -> None:
    import hashlib

    payloads: dict[str, bytes] = {}
    logical_tables: list[dict[str, Any]] = []
    for name in mod.BENCHMARK_TABLE_NAMES:
        raw = f"parquet-bytes-for-{name}".encode()
        sha = hashlib.sha256(raw).hexdigest()
        url = f"https://example.test/objects/{sha}/{name}.parquet"
        payloads[url] = raw
        logical_tables.append(
            {
                "table_name": name,
                "members": [
                    {
                        "url": url,
                        "sha256": sha,
                        "size": len(raw),
                        "remote_key": f"data/objects/{sha}/{name}.parquet",
                    }
                ],
            }
        )
    rel_url = "https://example.test/rel/release.manifest.json"
    cat_url = "https://example.test/current.json"
    payloads[cat_url] = json.dumps(
        {"release_manifest": {"remote_key": "rel/release.manifest.json"}}
    ).encode()
    payloads[rel_url] = json.dumps({"logical_tables": logical_tables}).encode()

    calls: list[str] = []

    def _fake_fetch(url: str, *, user_agent: str = mod.DEFAULT_BENCHMARK_USER_AGENT) -> bytes:
        assert "civictechdc/dad_data" in user_agent
        calls.append(url)
        return payloads[url]

    cache_dir = tmp_path / "cache"
    paths_1 = mod.ensure_benchmarks(
        cache_dir, catalog_url=cat_url, base_url="https://example.test", fetcher=_fake_fetch
    )
    assert set(paths_1.keys()) == set(mod.BENCHMARK_TABLE_NAMES)
    assert len(calls) == 5

    # Second call reuses verified local cache with zero fetches.
    calls.clear()
    paths_2 = mod.ensure_benchmarks(
        cache_dir, catalog_url=cat_url, base_url="https://example.test", fetcher=_fake_fetch
    )
    assert paths_2 == paths_1
    assert calls == []


def test_p0_p1_review_regressions(tmp_path: Path) -> None:
    """Cover all 4 P0 blockers and 3 P1 review fixes end-to-end."""
    from r2_silver_intake.intake import gold_bridge as gb

    in_dir = tmp_path / "inputs"
    in_dir.mkdir(parents=True, exist_ok=True)
    bench_paths = write_benchmarks(tmp_path / "benchmarks")

    cvr_rows = [
        # P0 #1: Metadata leaks ('Counting', 'District', '5.11.3.1', 'Write-in Type') excluded
        # and President beats Coroner at identical ballot counts.
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="Counting",
            votes=1000,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="5.11.3.1",
            votes=1000,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="For Coroner",
            votes=1000,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="Presidential Electors",
            votes=985,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="Presidential Electors",
            selection_name="UNDERVOTE",
            is_undervote=True,
            votes=15,
        ),
        # P1 #2: Write-in on non-top contest must NOT pollute top_contest writein_votes!
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier4_serp_nj/nj_camden_2024g_cvr.csv.gz",
            source_sha256="1" * 64,
            jurisdiction_name="Camden County, NJ",
            contest_name="Local Library Board",
            selection_name="Write-in",
            is_writein=True,
            votes=5,
        ),
        # P0 #3a: NYC Choice 2..5 of 5 excluded; Choice 1 of 5 kept.
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier24a_offyear_law_fec/nyc_2025_primary_rcv/2025_Primary_CVR.zip",
            source_sha256="2" * 64,
            jurisdiction_name="New York City, NY",
            election_label="2025 Primary",
            contest_name="DEM Mayor Choice 1 of 5 Citywide (026916)",
            votes=500,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier24a_offyear_law_fec/nyc_2025_primary_rcv/2025_Primary_CVR.zip",
            source_sha256="2" * 64,
            jurisdiction_name="New York City, NY",
            election_label="2025 Primary",
            contest_name="DEM Mayor Choice 2 of 5 Citywide (226916)",
            votes=500,
        ),
        # P0 #3b: AK 2026 dominion_json_cvr summed RCV without rcv_rank_ tags (unbenchmarked)
        # picks repeated 1x statewide cluster (290217) instead of summed RCV (580987).
        _cvr_row(
            vendor_format="dominion_json_cvr",
            source_r2_key="raw/fetched-tier-bc/tier3_ak/ak_2026G_CVR_Export.zip",
            source_sha256="3" * 64,
            jurisdiction_name="AK",
            election_label="2026",
            contest_name="Governor / Lieutenant Governor",
            votes=580987,
        ),
        _cvr_row(
            vendor_format="dominion_json_cvr",
            source_r2_key="raw/fetched-tier-bc/tier3_ak/ak_2026G_CVR_Export.zip",
            source_sha256="3" * 64,
            jurisdiction_name="AK",
            election_label="2026",
            contest_name="BM#2 24ESEG",
            votes=290217,
        ),
        _cvr_row(
            vendor_format="dominion_json_cvr",
            source_r2_key="raw/fetched-tier-bc/tier3_ak/ak_2026G_CVR_Export.zip",
            source_sha256="3" * 64,
            jurisdiction_name="AK",
            election_label="2026",
            contest_name="BM#3 25USCV",
            votes=290217,
        ),
        _cvr_row(
            vendor_format="dominion_json_cvr",
            source_r2_key="raw/fetched-tier-bc/tier3_ak/ak_2026G_CVR_Export.zip",
            source_sha256="3" * 64,
            jurisdiction_name="AK",
            election_label="2026",
            contest_name="Supreme Court - Pate",
            votes=290217,
        ),
        # P1 #1: Pueblo CO 2022 recount dropped when scope='all' exists (no 2.0x doubling).
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier29b_cms_fresh_cvr/co/pueblo_2022g_cvr_redacted.xlsx",
            source_sha256="4" * 64,
            jurisdiction_name="Pueblo County, CO",
            election_label="2022 General",
            contest_name="Governor",
            votes=600,
        ),
        _cvr_row(
            source_r2_key="raw/fetched-tier-bc/tier29b_cms_fresh_cvr/co/pueblo_2022g_recount_cvr_redacted.xlsx",
            source_sha256="5" * 64,
            jurisdiction_name="Pueblo County, CO",
            election_label="2022 General Recount",
            contest_name="Governor",
            votes=599,
        ),
    ]
    cvr_p = in_dir / "reg_cvr.parquet"
    pq.write_table(pa.Table.from_pylist(cvr_rows, schema=CVR_SCHEMA), cvr_p)

    # P0 #4: ENR blank election_date emits 'unknown', never "".
    enr_p = in_dir / "reg_enr.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                _enr_row(
                    source_r2_key="raw/fetched-tier-bc/tier11_highroi_ev/orange-county-ny_GE2026.json.gz",
                    election_name="2026 General",
                    election_date="",
                    votes=400,
                )
            ],
            schema=ENR_SCHEMA,
        ),
        enr_p,
    )

    # P0 #2: Archive PDFs with ::member.pdf preserve distinct members sharing outer zip SHA,
    # dedup duplicate zips at different paths, and resolve nealmcb_auditcenter CO via fallback.
    pdf_p = in_dir / "reg_pdf_summary.parquet"
    pq.write_table(
        pa.Table.from_pylist(
            [
                _pdf_row(
                    source_r2_key="raw/fetched-tier-bc/tier29d_hays_tx_chrome/tx/hays_2022.zip::2022/a.pdf",
                    source_sha256="f" * 64,
                    doc_category="canvass_or_reconciliation",
                    detected_years_json="[2022]",
                    title_preview="Hays County 2022 Official Canvass",
                ),
                _pdf_row(
                    source_r2_key="raw/fetched-tier-bc/tier29d_hays_tx_chrome/tx/hays_2022.zip::2022/b.pdf",
                    source_sha256="f" * 64,
                    doc_category="canvass_or_reconciliation",
                    detected_years_json="[2022]",
                    title_preview="Hays County 2022 Official Reconciliation",
                ),
                _pdf_row(
                    source_r2_key="raw/fetched-tier-bc/tier29d_hays_tx_chrome/tx/hays_2022_copy.zip::2022/a.pdf",
                    source_sha256="f" * 64,
                    doc_category="canvass_or_reconciliation",
                    detected_years_json="[2022]",
                    title_preview="Hays County 2022 Official Canvass",
                ),
                _pdf_row(
                    source_r2_key="raw/fetched-tier-bc/nealmcb_auditcenter/nealmcb_auditcenter_repo.zip::2017/notice.pdf",
                    source_sha256="a" * 63 + "9",
                    source_group="nealmcb_auditcenter",
                    doc_category="post_election_audit",
                    detected_years_json="[2017]",
                    title_preview="STATE OF COLORADO Department of State",
                ),
            ],
            schema=PDF_SUMMARY_SCHEMA,
        ),
        pdf_p,
    )

    stage = tmp_path / "stage_reg"
    manifest = mod.build_rollups_from_local_files(
        cvr_files=[("silver/v1/cvr_canonical/reg_cvr.parquet", cvr_p)],
        enr_files=[enr_p],
        pdf_summary_files=[pdf_p],
        benchmark_paths=bench_paths,
        mirror_stage_dir=stage,
        canary_targets=True,
    )
    assert all(g["passed"] for g in manifest["gates_report"].values())

    frows = {
        (r["Year"], r["geo_code"], r["trust_lane"]): r
        for r in pq.read_table(stage / mod.CVR_FORENSICS_FILENAME).to_pylist()
    }
    camden = frows[(2024, "34007", "official")]
    assert camden["top_contest_name"] == "Presidential Electors"
    assert camden["writein_votes"] == 0.0  # scoped to top_contest, ignores Library Board 5!
    nyc = frows[(2025, "NYC", "official")]
    assert nyc["n_contests"] == 1  # Choice 2 of 5 dropped!
    assert nyc["all_contests_ballot_evaluations"] == 500.0
    ak26 = frows[(2026, "STATE:AK", "official")]
    assert ak26["top_contest_ballots_evaluated"] == 290217.0
    pueblo = frows[(2022, "08101", "official")]
    assert pueblo["top_contest_ballots_evaluated"] == 600.0  # recount excluded!
    assert manifest["metrics"]["cvr_exclusions_by_reason"]["overlapping_full_scope_dropped"] == 1

    erows = pq.read_table(stage / mod.ENR_BALLOT_MODE_FILENAME).to_pylist()
    assert erows[0]["election_date"] == "2026-11-03" or erows[0]["election_date"] == "unknown"
    assert "" not in {r["election_date"] for r in erows}

    crows = {
        (r["Year"], r["State_Abbr"], r["geo_code"]): r
        for r in pq.read_table(stage / mod.COVERAGE_FILENAME).to_pylist()
    }
    assert (
        crows[(2022, "TX", "STATE:TX")]["official_pdf_doc_count"] == 2
    )  # a.pdf + b.pdf, copy deduped
    assert crows[(2017, "CO", "STATE:CO")]["official_audit_pdf_count"] == 1

    # P1 #3: gold_bridge checks (Dallas _-_2.xlsx partial, 14-digit export timestamp, AK 2024G).
    is_p, reason = gb.is_partial_cvr_coverage(
        "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_nov_gen_CVR_Records_-_2.xlsx",
        extra_keys=(
            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_nov_gen_CVR_Records_-_3.xlsx",
        ),
    )
    assert is_p is True and reason == "dallas_tx_2024g_missing_part1"
    is_p_prim, _ = gb.is_partial_cvr_coverage(
        "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_mar_pri_2024_Joint_Primary_CVR_-_2.xlsx",
        extra_keys=(
            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_mar_pri_2024_Joint_Primary_CVR.xlsx",
            "raw/fetched-tier-bc/tier7_hcr_gov_cvr/tx/dallas_2024_mar_pri_2024_Joint_Primary_CVR_-_1.xlsx",
        ),
    )
    assert is_p_prim is False
    assert (
        gb._split_guard_token(
            "raw/fetched-tier-bc/votedatabase_cvr_mirror/co/pre2024__alamosa__Modified_CVR_Export_20201113151026.csv.gz"
        )
        == ""
    )
    ak24_geo = gb.resolve_silver_geo(
        "raw/fetched-tier-bc/ak/ak_cvr_rcv_summary/CVR_Export_20241130154411.zip",
        jurisdiction_name="AK",
    )
    assert ak24_geo.election_year == 2024 and ak24_geo.election_type == "general"

    # P1 #3: MIRROR_KEY_RE rejects trailing newline via fullmatch.
    bad_key = f"raw/dad_data_mirrors/{'a' * 64}/silver_coverage_rollup.parquet\n"
    assert mod.MIRROR_KEY_RE.fullmatch(bad_key) is None

    # P0 #4 negative test: Gate 1 rejects blank election_date="".
    etbl = pq.read_table(stage / mod.ENR_BALLOT_MODE_FILENAME)
    bad_enr_rows = etbl.to_pylist()
    bad_enr_rows[0]["election_date"] = ""
    _rewrite_manifest_entry(
        stage,
        manifest,
        mod.ENR_BALLOT_MODE_TABLE,
        pa.Table.from_pylist(bad_enr_rows, schema=mod.ENR_BALLOT_MODE_SCHEMA),
    )
    with pytest.raises(mod.RollupGateError) as exc_g1:
        mod.validate_rollups_and_gates(
            stage, manifest, build_metrics=manifest["metrics"], canary_targets=True
        )
    assert exc_g1.value.gates_report["gate_01_schema_and_pks"]["passed"] is False

    # Restore ENR, then verify Gate 6 rejects non-canonical suppression_reason.
    _rewrite_manifest_entry(stage, manifest, mod.ENR_BALLOT_MODE_TABLE, etbl)
    mtbl = pq.read_table(stage / mod.CVR_BALLOT_METHOD_FILENAME)
    bad_m_rows = mtbl.to_pylist()
    bad_m_rows[0]["suppression_reason"] = "complementary_k11"
    _rewrite_manifest_entry(
        stage,
        manifest,
        mod.CVR_BALLOT_METHOD_TABLE,
        pa.Table.from_pylist(bad_m_rows, schema=mod.CVR_BALLOT_METHOD_SCHEMA),
    )
    with pytest.raises(mod.RollupGateError) as exc_g6:
        mod.validate_rollups_and_gates(
            stage, manifest, build_metrics=manifest["metrics"], canary_targets=True
        )
    assert exc_g6.value.gates_report["gate_06_k11_and_complementary_suppression"]["passed"] is False


def _method_input_row(method: str, raw_ballots_cast: int) -> dict[str, Any]:
    return {
        "Year": 2024,
        "State_Abbr": "MI",
        "geo_code": "26045",
        "election_type": "general",
        "trust_lane": "official",
        "voting_method_group": method,
        "county_fips_2022": "26045",
        "raw_ballots_cast": raw_ballots_cast,
    }


def _tampered_method_table(rows: list[dict[str, Any]]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=mod.CVR_BALLOT_METHOD_SCHEMA)


def test_k11_multirow_residual_and_slack_closure_and_gate_06() -> None:
    # Ticket repro: 3 + 4 = 7 < 11 must pull in smallest remaining positive row (in_person_ed=50).
    repro_out = mod._apply_k11_and_complementary_suppression(
        [
            _method_input_row("provisional", 3),
            _method_input_row("other_or_all", 4),
            _method_input_row("mail_absentee", 50),
            _method_input_row("in_person_ed", 50),
        ]
    )
    by_m = {r["voting_method_group"]: r for r in repro_out}
    assert by_m["provisional"]["is_suppressed"] is True
    assert by_m["other_or_all"]["is_suppressed"] is True
    assert by_m["in_person_ed"]["is_suppressed"] is True
    assert by_m["in_person_ed"]["suppression_reason"] == "k11_complement"
    assert by_m["mail_absentee"]["is_suppressed"] is False
    assert 107 - int(by_m["mail_absentee"]["ballots_cast"]) == 57
    assert (
        mod.validate_gate_06_k11_and_complementary_suppression(
            _tampered_method_table(repro_out), None
        )
        == []
    )

    # Tight boundary: 3 + 8 = 11 across 2 positive suppressed rows -> slack 10 < 11.
    slack_out = mod._apply_k11_and_complementary_suppression(
        [
            _method_input_row("provisional", 3),
            _method_input_row("other_or_all", 8),
            _method_input_row("mail_absentee", 50),
            _method_input_row("in_person_ed", 50),
        ]
    )
    slack_by_m = {r["voting_method_group"]: r for r in slack_out}
    assert slack_by_m["in_person_ed"]["is_suppressed"] is True
    assert slack_by_m["in_person_ed"]["suppression_reason"] == "k11_complement"
    assert slack_by_m["mail_absentee"]["is_suppressed"] is False
    assert (
        mod.validate_gate_06_k11_and_complementary_suppression(
            _tampered_method_table(slack_out), None
        )
        == []
    )

    # Unresolvable group (3 + 4 + 0, total=7) collapses cleanly to full suppression.
    collapse_out = mod._apply_k11_and_complementary_suppression(
        [
            _method_input_row("provisional", 3),
            _method_input_row("other_or_all", 4),
            _method_input_row("mail_absentee", 0),
        ]
    )
    assert all(r["is_suppressed"] for r in collapse_out)
    assert (
        mod.validate_gate_06_k11_and_complementary_suppression(
            _tampered_method_table(collapse_out), None
        )
        == []
    )

    # Unresolvable slack boundary with zero-ballot row (5 + 6 + 0, total=11) suppresses all.
    collapse_slack = mod._apply_k11_and_complementary_suppression(
        [
            _method_input_row("provisional", 5),
            _method_input_row("other_or_all", 6),
            _method_input_row("mail_absentee", 0),
        ]
    )
    assert all(r["is_suppressed"] for r in collapse_slack)
    assert collapse_slack[0]["suppression_reason"] == "k11_complement"
    assert (
        mod.validate_gate_06_k11_and_complementary_suppression(
            _tampered_method_table(collapse_slack), None
        )
        == []
    )

    # Planted negative control: unmasked residual-7 leak fails Gate 6.
    leaked_residual = [
        {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": "26045",
            "election_type": "general",
            "trust_lane": "official",
            "voting_method_group": "provisional",
            "county_fips_2022": "26045",
            "ballots_cast": None,
            "county_total_ballots": 107,
            "ballot_share": None,
            "is_suppressed": True,
            "suppression_reason": "k11_small_cell",
        },
        {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": "26045",
            "election_type": "general",
            "trust_lane": "official",
            "voting_method_group": "other_or_all",
            "county_fips_2022": "26045",
            "ballots_cast": None,
            "county_total_ballots": 107,
            "ballot_share": None,
            "is_suppressed": True,
            "suppression_reason": "k11_small_cell",
        },
        {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": "26045",
            "election_type": "general",
            "trust_lane": "official",
            "voting_method_group": "mail_absentee",
            "county_fips_2022": "26045",
            "ballots_cast": 50,
            "county_total_ballots": 107,
            "ballot_share": 50 / 107,
            "is_suppressed": False,
            "suppression_reason": "",
        },
        {
            "Year": 2024,
            "State_Abbr": "MI",
            "geo_code": "26045",
            "election_type": "general",
            "trust_lane": "official",
            "voting_method_group": "in_person_ed",
            "county_fips_2022": "26045",
            "ballots_cast": 50,
            "county_total_ballots": 107,
            "ballot_share": 50 / 107,
            "is_suppressed": False,
            "suppression_reason": "",
        },
    ]
    errs_res = mod.validate_gate_06_k11_and_complementary_suppression(
        _tampered_method_table(leaked_residual), None
    )
    assert any("residual 7 < 11" in e for e in errs_res)

    # Planted negative control: unmasked slack-10 leak (3 + 8 = 11) fails Gate 6.
    leaked_slack = [
        {
            **r,
            "county_total_ballots": 111,
            "ballot_share": (50 / 111 if not r["is_suppressed"] else None),
        }
        for r in leaked_residual
    ]
    errs_slack = mod.validate_gate_06_k11_and_complementary_suppression(
        _tampered_method_table(leaked_slack), None
    )
    assert any("residual slack 10 < 11" in e for e in errs_slack)


@pytest.mark.parametrize("bad_min_k", [10, 0, -5, True, False, 11.0])
def test_k11_suppression_and_gate_06_reject_invalid_min_k(bad_min_k: Any) -> None:
    rows = [_method_input_row("mail_absentee", 50)]
    with pytest.raises(ValueError, match="min_k"):
        mod._apply_k11_and_complementary_suppression(rows, min_k=bad_min_k)
    with pytest.raises(ValueError, match="min_k"):
        mod.validate_gate_06_k11_and_complementary_suppression(None, None, min_k=bad_min_k)


def test_k11_suppression_rejects_negative_ballots_cast() -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        mod._apply_k11_and_complementary_suppression([_method_input_row("mail_absentee", -1)])


@pytest.mark.parametrize("top_eval", [0.0, None])
def test_gate_06_writein_uses_top_contest_denom_only(top_eval: float | None) -> None:
    ftbl = pa.Table.from_pylist(
        [
            {
                "writein_votes": 25.0,
                "top_contest_ballots_evaluated": top_eval,
                "all_contests_ballot_evaluations": 1000.0,
            }
        ],
        schema=pa.schema(
            [
                ("writein_votes", pa.float64()),
                ("top_contest_ballots_evaluated", pa.float64()),
                ("all_contests_ballot_evaluations", pa.float64()),
            ]
        ),
    )
    errs = mod.validate_gate_06_k11_and_complementary_suppression(None, ftbl)
    assert any("unmasked writein_votes=25.0 vs denom=0.0" in e for e in errs)


def test_gate_06_rejects_writein_ge_top_contest_denom() -> None:
    ftbl = pa.Table.from_pylist(
        [
            {
                "writein_votes": 25.0,
                "top_contest_ballots_evaluated": 25.0,
                "all_contests_ballot_evaluations": 1000.0,
            }
        ],
        schema=pa.schema(
            [
                ("writein_votes", pa.float64()),
                ("top_contest_ballots_evaluated", pa.float64()),
                ("all_contests_ballot_evaluations", pa.float64()),
            ]
        ),
    )
    errs = mod.validate_gate_06_k11_and_complementary_suppression(None, ftbl)
    assert any("unmasked writein_votes=25.0" in e for e in errs)


@pytest.mark.parametrize(
    "bad_key",
    [
        "silver_private\\v1\\x.parquet",
        "SILVER_PRIVATE/v1/x.parquet",
        "/silver_private/v1/x.parquet",
        "foo\\SILVER_PRIVATE\\bar.parquet",
    ],
)
def test_private_enclave_key_rejected_by_select_and_gate_09(bad_key: str) -> None:
    assert mod.is_private_enclave_r2_key(bad_key) is True
    bad_cat = {
        "release_ordinal": 3,
        "families": {"cvr_canonical": {"artifacts": [{"silver_r2_key": bad_key}]}},
    }
    with pytest.raises(ValueError, match="Refusing private-enclave key in public catalog"):
        mod.select_catalog_artifacts(bad_cat, {"entries": {}})
    errs = mod.validate_gate_09_private_enclave_and_nationscape({"input_silver_r2_keys": [bad_key]})
    assert any("private enclave key read" in e for e in errs)


def test_pdf_tables_parquet_case_and_backslash_guards() -> None:
    assert mod.is_private_enclave_r2_key("silver/v1/not_silver_private/x.parquet") is False
    bad_tables_key = "silver\\v1\\pdf_reports\\foo_TABLES.PARQUET"
    assert mod.is_pdf_tables_parquet_key(bad_tables_key) is True
    errs = mod.validate_gate_09_private_enclave_and_nationscape(
        {"input_silver_r2_keys": [bad_tables_key]}
    )
    assert any("pdf tables parquet read" in e for e in errs)

    cat = {
        "release_ordinal": 3,
        "families": {
            "cvr_canonical": {"artifacts": []},
            "enr": {"artifacts": []},
            "pdf_reports": {
                "artifacts": [
                    {"silver_r2_key": "silver/v1/pdf_reports/GOOD_SUMMARY.PARQUET"},
                    {"silver_r2_key": bad_tables_key},
                ]
            },
        },
    }
    sel = mod.select_catalog_artifacts(cat, {"entries": {}})
    assert [a["silver_r2_key"] for a in sel["pdf_reports"]] == [
        "silver/v1/pdf_reports/GOOD_SUMMARY.PARQUET"
    ]


def test_underscore_token_classification_helpers() -> None:
    assert mod._map_voting_method_group("abs_1") == "mail_absentee"
    assert mod._map_voting_method_group("polls_1") == "in_person_ed"
    assert mod._map_voting_method_group("eday_2") == "in_person_ed"
    assert mod._map_voting_method_group("early_voting") == "early_in_person"
    assert mod._map_voting_method_group("provisional_ballot") == "provisional"
    assert mod._map_voting_method_group("abstract") == "other_or_all"
    assert mod._map_voting_method_group("cabs") == "other_or_all"

    assert mod._map_enr_vote_type("abs_total") == (False, "mail_absentee")
    assert mod._map_enr_vote_type("abs_ip") == (False, "mail_absentee")
    assert mod._map_enr_vote_type("abs_mail") == (False, "mail_absentee")
    assert mod._map_enr_vote_type("election_day") == (False, "in_person_ed")
    assert mod._map_enr_vote_type("in_person") == (False, "in_person_ed")
    assert mod._map_enr_vote_type("abstract") == (False, "other_mode")
    assert mod._map_enr_vote_type("TOTAL") == (True, "all_modes_unsplit")
    assert mod._map_enr_vote_type("Total Votes") == (True, "all_modes_unsplit")

    assert mod._top_of_ticket_priority("US_PRESIDENT") == 5
    assert mod._top_of_ticket_priority("STATE_GOVERNOR") == 3
    assert mod._top_of_ticket_priority("GOVERNOR_AND_LT_GOVERNOR") == 3
    assert mod._top_of_ticket_priority("BOROUGH_PRESIDENT") == 0
    assert mod._top_of_ticket_priority("LIEUTENANT_GOVERNOR") == 0
    assert mod._top_of_ticket_priority("U_S_SENATE") == 4
    assert mod._top_of_ticket_priority("U_S_HOUSE") == 2
