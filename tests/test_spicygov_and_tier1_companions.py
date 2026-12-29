"""Wave 3C regression, ODCS contract, and planted negative-control tests.

Covers:
1. ALFIN `county_finances.sql` `alfin_has_county_gov IS NULL` guard whenever dollars are NULL.
2. Verified Voting 2024 <-> EAC Voting Systems manufacturer/model normalization and linkage quality.
3. Prose-only citation bridge (`extract_prose_citations`): `upstream_errata.csv` fail-closed guard,
   0 hits on `EAVS_TIME_SERIES_2004_2024`, state EO / state P.L. rejection without RefSpec
   membership, unconditional federal kinds, dropped kinds, truncated=True refusal, and exact
   per-table column allowlists.
4. SpicyGov CISA .gov & OpenStates builder guards (`@` PII leak guard, plain-English copy guard,
   5 MiB size cap, independent-city & NE/WI VCU ambiguity exclusion, US/retired filtering, and
   deterministic byte-identical Parquet outputs).
5. ODCS v3.2.0 schema, PK, CSV integrity, zero-leak checks, and EAC NOC/ECO JSON:API SQL transforms.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from ddk.contract_run import plan_tables, write_job
from ddk.core import check_project, load_project
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[1]
R2_TOOLS = ROOT / "tools" / "r2_silver_intake"
if str(R2_TOOLS) not in sys.path:
    sys.path.insert(0, str(R2_TOOLS))

from r2_silver_intake.cli.build_spicygov_civic_context import (
    CISA_SCOPE_LABEL,
    FORBIDDEN_EVALUATIVE_PHRASES,
    PROSE_TABLE_COLUMN_ALLOWLIST,
    RefSpecCitationAllowlist,
    assert_parquet_size_cap,
    assert_plain_english_cisa_copy,
    assert_zero_email_pii,
    build_cisa_dotgov_coverage,
    build_openstates_summary,
    extract_prose_citations,
)
from r2_silver_intake.cli.prose_citation_bridge import RawCitationCandidate

import read

WAVE3C_CONTRACTS = (
    "federated_cisa_dotgov_coverage",
    "federated_openstates_summary",
    "eac_notices_of_clarification",
    "eac_engineering_change_orders",
    "eac_eavs_2026_crosswalk",
    "federal_election_authority_anchors",
)

VENDOR_CANONICAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("es&s", re.compile(r"\b(?:es&s|election systems\s*&\s*software)\b", re.IGNORECASE)),
    (
        "dominion",
        re.compile(r"\b(?:dominion|liberty vote|democracy suite|imagecast)\b", re.IGNORECASE),
    ),
    ("hart intercivic", re.compile(r"\bhart\s+intercivic\b", re.IGNORECASE)),
    ("clear ballot", re.compile(r"\bclear\s+ballot\b", re.IGNORECASE)),
    ("unisyn", re.compile(r"\bunisyn\b", re.IGNORECASE)),
    ("microvote", re.compile(r"\bmicrovote\b", re.IGNORECASE)),
    ("premier/diebold", re.compile(r"\b(?:premier election|diebold)\b", re.IGNORECASE)),
    ("sequoia", re.compile(r"\bsequoia\b", re.IGNORECASE)),
)


def normalize_voting_vendor(raw_name: str | None) -> str | None:
    """Normalize Verified Voting and EAC Voting Systems manufacturer strings to canonical vendor."""
    if not raw_name or not raw_name.strip():
        return None
    cleaned = raw_name.strip()
    if cleaned.lower() in {"not applicable", "n/a", "na", "none", "unknown", "unknown vendor"}:
        return None
    for canonical, pattern in VENDOR_CANONICAL_PATTERNS:
        if pattern.search(cleaned):
            return canonical
    return None


# ---------------------------------------------------------------------------
# 1. ALFIN county_finances.sql negative-control guard
# ---------------------------------------------------------------------------


def test_county_finances_sql_enforces_null_has_county_gov_when_dollars_null() -> None:
    sql_text = (ROOT / "answers" / "tables" / "county_finances.sql").read_text(encoding="utf-8")
    assert "CASE WHEN NOT is_skipped THEN has_county_gov END AS alfin_has_county_gov" in sql_text

    con = duckdb.connect()
    try:
        con.execute(
            """
            CREATE TABLE alfin_county_units (
                "Year" BIGINT,
                county_fips_2022 VARCHAR,
                is_full_count_year BOOLEAN,
                has_county_gov BOOLEAN,
                county_gov_code_89_total_usd DOUBLE,
                code_89_total_usd DOUBLE,
                county_gov_general_expenditure_usd DOUBLE,
                total_general_expenditure_usd DOUBLE
            );
            INSERT INTO alfin_county_units VALUES
                -- 01001: county gov present in full-count 2022, skipped in 2023 sample
                (2022, '01001', true,  true,  500000.0, 900000.0, 2000000.0, 4000000.0),
                (2023, '01001', false, false, NULL,     350000.0, NULL,      1500000.0),
                -- 09110: CT planning region with no county gov in either full-count or sample year
                (2022, '09110', true,  false, NULL,     800000.0, NULL,      5000000.0),
                (2023, '09110', false, false, NULL,     820000.0, NULL,      5100000.0),
                -- 01003: county gov present in 2022 but zero/null dollars in 2024 sample
                (2022, '01003', true,  true,  400000.0, 600000.0, 1800000.0, 2500000.0),
                (2024, '01003', false, false, NULL,     NULL,     NULL,      NULL);
            """
        )
        # 1a. Evaluate the exact SELECT projection BEFORE the WHERE filter to prove skipped rows
        # have NULL dollars AND NULL alfin_has_county_gov (never leaking FALSE).
        unfiltered_sql = re.sub(
            r"\nWHERE\s+general\s*>\s*0\s+OR\s+total\s*>\s*0\s*$", "", sql_text.strip()
        )
        all_rows = {(r[0], r[1]): r[2:] for r in con.execute(unfiltered_sql).fetchall()}
        # Skipped county 01001 in 2023 must have NULL dollars AND NULL alfin_has_county_gov
        assert all_rows[(2023, "01001")][0] is None
        assert all_rows[(2023, "01001")][1] is None
        assert all_rows[(2023, "01001")][3] is None
        # Skipped county 01003 in 2024 must also have NULL dollars AND NULL alfin_has_county_gov
        assert all_rows[(2024, "01003")][0] is None
        assert all_rows[(2024, "01003")][1] is None
        assert all_rows[(2024, "01003")][3] is None
        # Every row where both dollar columns are NULL must have alfin_has_county_gov IS NULL
        for key, vals in all_rows.items():
            if vals[0] is None and vals[1] is None:
                assert vals[3] is None, f"row {key} leaked non-NULL alfin_has_county_gov={vals[3]}"

        # 1b. Evaluate full SQL including WHERE filter: skipped rows excluded, valid rows retained
        kept = {(r[0], r[1]): r[2:] for r in con.execute(sql_text).fetchall()}
        assert (2023, "01001") not in kept
        assert (2024, "01003") not in kept
        assert kept[(2022, "01001")][3] is True
        assert kept[(2022, "01001")][4] == "county_gov_only"
        assert kept[(2022, "09110")][3] is False
        assert kept[(2023, "09110")][3] is False
        assert kept[(2023, "09110")][4] == "all_local_units_combined"
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 2. Verified Voting 2024 <-> EAC Voting Systems manufacturer/model linkage
# ---------------------------------------------------------------------------


def test_verified_voting_to_eac_vendor_and_model_linkage_quality() -> None:
    eac_systems = [
        ("Election Systems & Software, Inc (ES&S)", "EVS 6.3.0.0"),
        (
            "Dominion Voting Systems Corp (This company was purchased by Liberty Vote USA Inc. )",
            "Democracy Suite 5.17",
        ),
        ("Hart InterCivic, Inc.", "Verity Voting 2.7"),
        ("Clear Ballot Group, Inc.", "ClearVote 2.4"),
        (
            "Unisyn Voting Solutions (a division of International Lottery and Totalizator, Inc)",
            "OpenElect 2.2",
        ),
        ("MicroVote General Corp.", "EMS 4.2"),
        (
            "Premier Election Solutions, Inc. (formerly Diebold Election Systems, Inc.)  ",
            "Assure 1.2",
        ),
    ]
    eac_vendors = {normalize_voting_vendor(mfg) for mfg, _ in eac_systems}
    assert None not in eac_vendors

    verified_voting_samples = [
        ("ES&S", "ExpressTouch"),
        ("ES&S", "DS200"),
        ("Dominion", "ImageCast X DRE"),
        ("Liberty Vote", "ImageCast Central"),
        ("Hart InterCivic", "Verity Touch"),
        ("Clear Ballot", "ClearVote ClearCast"),
        ("Unisyn", "OpenElect FVT"),
        ("MicroVote", "Infinity"),
        ("Premier/Diebold", "AccuVote-TSX"),
    ]
    linked = sum(
        1 for maker, _ in verified_voting_samples if normalize_voting_vendor(maker) in eac_vendors
    )
    assert linked / len(verified_voting_samples) == 1.0

    # Negative controls: non-equipment placeholders never falsely link to EAC certified vendors
    for bad_maker in ("Not Applicable", "N/A", "Unknown Vendor", "Hand Counted Paper", "", None):
        assert normalize_voting_vendor(bad_maker) is None


# ---------------------------------------------------------------------------
# 3. Prose-only citation bridge planted negative controls & allowlist tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_source",
    [
        "upstream_errata",
        "upstream_errata.csv",
        "answers/assets/upstream_errata.csv",
        "UPSTREAM_ERRATA.CSV",
    ],
)
def test_prose_citations_fails_closed_on_upstream_errata(bad_source: str) -> None:
    rows = [{"note": "EAVS_TIME_SERIES_2004_2024 had shifted totals in 52 U.S.C. 10301"}]
    with pytest.raises(ValueError, match="upstream_errata"):
        extract_prose_citations(bad_source, rows, prefer_spicy_docs=False)


def test_prose_citations_zero_hits_on_eavs_time_series_filename_and_dropped_kinds() -> None:
    rows = [
        {
            "case_uid": "dd:1",
            "source_url": "https://example.org/52-usc-10301",
            "docket_number": "No. 24-1234",
            "case_name": "EAVS_TIME_SERIES_2004_2024 dispute",
            "citation_primary": None,
            "summary_excerpt": (
                "References EAVS_TIME_SERIES_2004_2024, docket EAC-2026-0001-0001, "
                "FY 2026 appropriations, and Section 2 of the Voting Rights Act."
            ),
            "topics": "list maintenance",
        }
    ]
    batch = extract_prose_citations(
        "purcell_litigation_cases",
        rows,
        row_key_field="case_uid",
        prefer_spicy_docs=False,
    )
    assert batch.rows_scanned == 1
    assert batch.truncated is False
    assert batch.hits == ()
    assert batch.dropped_kind_count >= 3


def test_prose_citations_blocks_state_eo_and_state_pl_without_refspec_membership() -> None:
    rows = [
        {
            "case_uid": "dd:2",
            "case_name": "State Governor EO & State Public Law Test",
            "citation_primary": "549 U.S. 1",
            "summary_excerpt": (
                "Challenging NJ Executive Order 177, NY Executive Order 202, "
                "state statute 278-public-2019, and Public Law 999-999 alongside "
                "federal Executive Order 14215, Executive Order 14248, Public Law 107-252, "
                "52 U.S.C. 10301, 11 CFR 9428.3, 11 CFR Part 9428, and OMB Control No. 3265-0006."
            ),
            "topics": "voting rights",
        }
    ]
    # Without RefSpec allowlist, ALL executive_order & public_law hits are rejected while
    # unconditional federal kinds are admitted.
    no_refspec = extract_prose_citations(
        "purcell_litigation_cases",
        rows,
        refspec_allowlist=None,
        row_key_field="case_uid",
        prefer_spicy_docs=False,
    )
    assert {(h.kind, h.canonical_key) for h in no_refspec.hits} == {
        ("us_reports_cite", "549-1"),
        ("usc_section", "52-10301"),
        ("cfr_section", "11-9428.3"),
        ("cfr_part", "11-9428"),
        ("omb_instrument", "3265-0006"),
    }
    assert no_refspec.dropped_unverified_count == 7

    # With RefSpec allowlist, ONLY verified federal EOs & Public Laws are admitted.
    allowlist = RefSpecCitationAllowlist(
        executive_orders=frozenset({"14215", "14248"}),
        public_laws=frozenset({"107-252", "103-31"}),
    )
    with_refspec = extract_prose_citations(
        "purcell_litigation_cases",
        rows,
        refspec_allowlist=allowlist,
        row_key_field="case_uid",
        prefer_spicy_docs=False,
    )
    admitted = {(h.kind, h.canonical_key, h.refspec_verified) for h in with_refspec.hits}
    assert ("executive_order", "14215", True) in admitted
    assert ("executive_order", "14248", True) in admitted
    assert ("public_law", "107-252", True) in admitted
    blocked_keys = {"177", "202", "278-public-2019", "999-999"}
    assert all(h.canonical_key not in blocked_keys for h in with_refspec.hits)
    assert with_refspec.dropped_unverified_count == 4


def test_prose_citations_enforces_exact_table_column_allowlists_and_truncation_guard() -> None:
    assert set(PROSE_TABLE_COLUMN_ALLOWLIST) == {
        "purcell_litigation_cases",
        "scotus_shadow_docket_elections",
        "courtlistener_purcell_citations",
    }
    # Citation planted ONLY in a non-allowlisted column yields 0 hits
    shadow_rows = [
        {
            "docket_number": "52 U.S.C. 10301",
            "file_path": "549 U.S. 1",
            "petitioner": "State Board",
            "respondent": "Voters",
            "action_text_excerpt": "Application denied.",
            "election_match_reason": "voting",
            "relief": "stay",
        }
    ]
    batch = extract_prose_citations(
        "scotus_shadow_docket_elections", shadow_rows, prefer_spicy_docs=False
    )
    assert batch.hits == ()

    # CourtListener allowlisted columns extract 549 U.S. 1 cleanly
    cl_rows = [
        {
            "cited_landmark_name": "Purcell v. Gonzalez",
            "cited_landmark_citation": "549 U.S. 1",
            "case_name": "Example v. Board",
            "parenthetical_text": "Applying 52 U.S.C. 10301 and 549 U.S. 1.",
        }
    ]
    cl_batch = extract_prose_citations(
        "courtlistener_purcell_citations", cl_rows, prefer_spicy_docs=False
    )
    assert {(h.kind, h.canonical_key) for h in cl_batch.hits} == {
        ("us_reports_cite", "549-1"),
        ("usc_section", "52-10301"),
    }

    # Unknown table fails closed
    with pytest.raises(ValueError, match="PROSE_TABLE_COLUMN_ALLOWLIST"):
        extract_prose_citations("unknown_table", [{"text": "52 U.S.C. 10301"}])

    # truncated=True from extractor fails closed
    def _truncated_extractor(_fields: dict[str, str]):
        cand = RawCitationCandidate("case_name", "us_reports_cite", "549-1", "549 U.S. 1")
        return ([cand], True, "fake")

    with pytest.raises(ValueError, match="truncated=False required"):
        extract_prose_citations(
            "purcell_litigation_cases",
            [{"case_name": "Purcell v. Gonzalez, 549 U.S. 1"}],
            extractor=_truncated_extractor,
        )


# ---------------------------------------------------------------------------
# 4. CISA .gov & OpenStates builder guards + offline DI builds
# ---------------------------------------------------------------------------


def test_cisa_copy_guard_pii_guard_and_size_cap(tmp_path: Path) -> None:
    assert_plain_english_cisa_copy(CISA_SCOPE_LABEL, "ok")
    for bad in FORBIDDEN_EVALUATIVE_PHRASES:
        with pytest.raises(ValueError, match="forbidden evaluative phrase"):
            assert_plain_english_cisa_copy(f"{CISA_SCOPE_LABEL} ({bad})", "bad")
    with pytest.raises(ValueError, match="must explicitly state"):
        assert_plain_english_cisa_copy("Some generic government domain text", "missing")

    # '@' email PII guard fails closed
    leaked = pa.table({"domain_name": ["clerk.gov"], "sample_domains": ["clerk@county.gov"]})
    with pytest.raises(ValueError, match="@"):
        assert_zero_email_pii(leaked, "test_table")

    # Size cap fails closed
    big = tmp_path / "oversized.parquet"
    big.write_bytes(b"x" * 2048)
    with pytest.raises(ValueError, match="exceeds"):
        assert_parquet_size_cap(big, max_bytes=1024)


def test_build_cisa_dotgov_coverage_offline_di_and_ambiguity_guards(tmp_path: Path) -> None:
    cisa_path = tmp_path / "cisa.parquet"
    counties_path = tmp_path / "counties.parquet"
    vcu_path = tmp_path / "vcu.parquet"

    pq.write_table(
        pa.table(
            {
                "domain_name": [
                    "autaugacountyal.gov",
                    "autaugavotes.gov",
                    "denvergov.gov",
                    "stlouis-mo.gov",
                    "cityofcharlack.gov",
                    "bedfordva.gov",
                    "bethel-ct.gov",
                    "altonnh.gov",
                    "manchesternh.gov",
                    "ci.verona.wi.gov",
                    "madisonpolicewi.gov",
                ],
                "domain_type_raw": [
                    "County",
                    "County",
                    "County",
                    "City",
                    "City",
                    "City",
                    "City",
                    "City",
                    "City",
                    "City",
                    "City",
                ],
                "organization_name": [
                    "Autauga County Commission",
                    "Autauga County Board of Elections",
                    "City and County of Denver",
                    "City of St. Louis",
                    "City of Charlack",
                    "Town of Bedford",
                    "Town of Bethel",
                    "Town of Alton",
                    "City of Manchester",
                    "City of Verona",
                    "Madison Police Department",
                ],
                "city": [
                    "Prattville",
                    "Prattville",
                    "Denver",
                    "St. Louis",
                    "Saint Louis",
                    "Bedford",
                    "Bethel",
                    "Alton",
                    "Manchester",
                    "Verona",
                    "Madison",
                ],
                "state": ["AL", "AL", "CO", "MO", "MO", "VA", "CT", "NH", "NH", "WI", "WI"],
                "has_security_contact_email": [
                    True,
                    False,
                    True,
                    True,
                    True,
                    True,
                    True,
                    False,
                    True,
                    True,
                    True,
                ],
                "observed_at": ["2026-12-24T08:16:56Z"] * 11,
            }
        ),
        cisa_path,
    )
    pq.write_table(
        pa.table(
            {
                "county_fips_2022": ["01001", "08031", "29510", "51019", "09110"],
                "State_Abbr": ["AL", "CO", "MO", "VA", "CT"],
                "county_name": [
                    "AUTAUGA COUNTY",
                    "DENVER COUNTY",
                    "ST. LOUIS CITY",
                    "BEDFORD COUNTY",
                    "CAPITOL PLANNING REGION",
                ],
            }
        ),
        counties_path,
    )
    pq.write_table(
        pa.table(
            {
                "canonical_geo_id": [
                    "0900104720",
                    "3300101060",
                    "3301145140-00",
                    "3301145140-01",
                    "5502582600",
                    "5502582625",
                    "5502548000",
                    "5502548025",
                ],
                "State_Abbr": ["CT", "NH", "NH", "NH", "WI", "WI", "WI", "WI"],
                "Jurisdiction_Name": [
                    "BETHEL TOWN",
                    "ALTON 00",
                    "MANCHESTER 00",
                    "MANCHESTER 01",
                    "CITY OF VERONA",
                    "TOWN OF VERONA",
                    "CITY OF MADISON",
                    "TOWN OF MADISON",
                ],
                "normalized_muni_name": [
                    "BETHEL",
                    "ALTON",
                    "MANCHESTER",
                    "MANCHESTER",
                    "VERONA",
                    "VERONA",
                    "MADISON",
                    "MADISON",
                ],
                "county_fips_2022": [
                    "09190",
                    "33001",
                    "33011",
                    "33011",
                    "55025",
                    "55025",
                    "55025",
                    "55025",
                ],
                "is_sub_county_vcu": [True] * 8,
            }
        ),
        vcu_path,
    )

    out1 = tmp_path / "out1.parquet"
    out2 = tmp_path / "out2.parquet"
    art1 = build_cisa_dotgov_coverage(
        cisa_parquet=cisa_path, counties_parquet=counties_path, vcu_parquet=vcu_path, out_path=out1
    )
    art2 = build_cisa_dotgov_coverage(
        cisa_parquet=cisa_path, counties_parquet=counties_path, vcu_parquet=vcu_path, out_path=out2
    )
    # Byte-identical deterministic build
    assert art1.sha256 == art2.sha256
    assert art1.metrics["email_at_chars"] == 0

    rows = {(r["geo_grain"], r["geo_code"]): r for r in pq.read_table(out1).to_pylist()}
    # Autauga matched 2 domains (1 election keyword)
    assert rows[("county", "01001")]["dotgov_domain_count"] == 2
    assert rows[("county", "01001")]["election_keyword_domain_count"] == 1
    # City and County of Denver matched
    assert rows[("county", "08031")]["dotgov_domain_count"] == 1
    # St. Louis City matched ONLY stlouis-mo.gov, NOT suburb cityofcharlack.gov!
    assert rows[("county", "29510")]["dotgov_domain_count"] == 1
    assert rows[("county", "29510")]["sample_domains"] == "stlouis-mo.gov"
    assert rows[("county", "29510")]["primary_match_tier"] == "independent_city"
    # CT planning region has 0 county .gov domains, while Bethel town matches at vcu_muni grain!
    assert rows[("county", "09110")]["dotgov_domain_count"] == 0
    assert rows[("vcu_muni", "0900104720")]["sample_domains"] == "bethel-ct.gov"
    # NH Alton matched; ambiguous multi-ward NH Manchester excluded
    assert rows[("vcu_muni", "3300101060")]["sample_domains"] == "altonnh.gov"
    assert ("vcu_muni", "3301145140-00") not in rows
    # WI explicit "City of Verona" matches City VCU; untyped "Madison Police Department" excluded
    assert rows[("vcu_muni", "5502582600")]["sample_domains"] == "ci.verona.wi.gov"
    assert ("vcu_muni", "5502548000") not in rows
    assert ("vcu_muni", "5502548025") not in rows

    # Planted '@' email leak in CISA input fails closed
    leaked_cisa = tmp_path / "cisa_leak.parquet"
    pq.write_table(
        pa.table(
            {
                "domain_name": ["leak.gov"],
                "domain_type_raw": ["County"],
                "organization_name": ["security@leak.gov"],
                "state": ["AL"],
                "has_security_contact_email": [True],
                "observed_at": ["2026-12-24T08:16:56Z"],
            }
        ),
        leaked_cisa,
    )
    with pytest.raises(ValueError, match="@"):
        build_cisa_dotgov_coverage(
            cisa_parquet=leaked_cisa,
            counties_parquet=counties_path,
            vcu_parquet=vcu_path,
            out_path=tmp_path / "fail.parquet",
        )


def test_build_openstates_summary_offline_di_filters_federal_and_retired(tmp_path: Path) -> None:
    people_path = tmp_path / "people.parquet"
    orgs_path = tmp_path / "orgs.parquet"
    pq.write_table(
        pa.table(
            {
                "ocd_person_id": ["p1", "p2", "p3", "p4", "p5"],
                "name": ["Rep A", "Gov B", "Ret C", "Sen US", "Rep CA"],
                "state_code": ["VA", "VA", "VA", "US", "CA"],
                "record_status": ["active", "active", "retired", "active", "active"],
                "role_bucket": [
                    "legislature",
                    "executive",
                    "retired",
                    "legislature",
                    "legislature",
                ],
            }
        ),
        people_path,
    )
    pq.write_table(
        pa.table(
            {
                "ocd_organization_id": ["ocd-org/1", "ocd-org/2", "ocd-org/3", "ocd-org/4"],
                "name": [
                    "Privileges and Elections",
                    "Transportation",
                    "House Committee on Rules",
                    "Elections and Redistricting",
                ],
                "classification": ["committee", "committee", "committee", "committee"],
                "state_code": ["VA", "VA", "US", "CA"],
            }
        ),
        orgs_path,
    )
    out = tmp_path / "openstates.parquet"
    art = build_openstates_summary(
        people_parquet=people_path,
        organizations_parquet=orgs_path,
        source_release_id="test-release-001",
        out_path=out,
    )
    rows = {r["State_Abbr"]: r for r in pq.read_table(out).to_pylist()}
    assert "US" not in rows
    assert set(rows) == {"CA", "VA"}
    assert rows["VA"]["active_state_officials_count"] == 2
    assert rows["VA"]["active_legislators_count"] == 1
    assert rows["VA"]["active_executives_count"] == 1
    assert rows["VA"]["state_committees_count"] == 2
    assert rows["VA"]["election_committees_count"] == 1
    assert rows["VA"]["election_committee_ocd_ids"] == "ocd-org/1"
    assert art.metrics["email_at_chars"] == 0


# ---------------------------------------------------------------------------
# 5. ODCS v3.2.0 schema, PK, CSV integrity, zero-leak & EAC SQL checks
# ---------------------------------------------------------------------------


def test_wave3c_odcs_contracts_schema_pks_mirror_keys_and_zero_leaks() -> None:
    home_leak_re = re.compile(r"(/" + r"Users/|/" + r"home/|" + chr(126) + r"/)")
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
    for stem in WAVE3C_CONTRACTS:
        path = ROOT / "sources" / f"{stem}.json"
        raw_text = path.read_text(encoding="utf-8")
        assert not home_leak_re.search(raw_text), f"{path.name} contains home-path leak"
        assert not email_re.search(raw_text), f"{path.name} contains email PII"

        doc = json.loads(raw_text)
        assert doc["apiVersion"] == "v3.2.0"
        assert doc["kind"] == "DataContract"
        assert doc["id"] == f"urn:dad-data:contract:{stem}"
        assert doc["status"] == "active"
        assert len(doc["schema"]) == 1
        table = doc["schema"][0]
        assert table["id"] == stem and table["name"] == stem
        pks = [p for p in table["properties"] if p.get("primaryKey")]
        assert pks, f"{stem} has no primaryKey columns"
        positions = [
            p["primaryKeyPosition"] for p in sorted(pks, key=lambda p: p["primaryKeyPosition"])
        ]
        assert positions == list(range(1, len(pks) + 1))

        # Verify by_hand + sha256 + mirror_key invariants match read.MIRROR_KEY_RE
        for server in doc.get("servers", []):
            cfg = next(
                (
                    prop["value"]
                    for prop in server.get("customProperties", [])
                    if prop.get("vendor") == "ddk" and prop.get("property") == "read"
                ),
                {},
            )
            if cfg.get("by_hand"):
                sha = cfg.get("sha256")
                mirror_key = cfg.get("mirror_key")
                assert isinstance(sha, str) and len(sha) == 64
                m = read.MIRROR_KEY_RE.fullmatch(mirror_key or "")
                assert m is not None and m.group(1) == sha

        if stem == "federated_cisa_dotgov_coverage":
            combined_copy = f"{doc['description']['purpose']} {doc['description']['limitations']}"
            assert_plain_english_cisa_copy(combined_copy, stem)


def test_curated_2026_eavs_crosswalk_and_federal_authority_anchors_csvs() -> None:
    # 1. Verify eac_eavs_2026_crosswalk.csv matches survey_lists.csv last_year=2024 items
    cw_path = ROOT / "sources" / "eac_eavs_2026_crosswalk.csv"
    with cw_path.open(encoding="utf-8") as fh:
        cw_rows = list(csv.DictReader(fh))
    pks = [r["timeseries_column"] for r in cw_rows]
    assert len(pks) == len(set(pks)) >= 12
    by_col = {r["timeseries_column"]: r for r in cw_rows}
    assert by_col["regtot_automatic"]["eavs_2024_code"] == "A4d"
    assert by_col["regtot_automatic"]["eavs_2026_draft_code_0001"] == "A9.5a-f"
    assert by_col["regtot_automatic"]["eavs_2026_final_code_0166"] == "A10a"
    assert by_col["regtot_automatic"]["double_count_risk"] == "true"
    assert by_col["confnotc_update"]["eavs_2024_code"] == "A10c"
    assert by_col["confnotc_update"]["eavs_2026_draft_code_0001"] == "A10b"
    assert by_col["confrsn_duplicate"]["retired_sentinel_code"] == "-66"
    assert by_col["regmerged_tot"]["eavs_2024_code"] == "A13"
    assert by_col["regmerged_tot"]["retired_sentinel_code"] == "-66"
    assert all(r["omb_control_number"] == "3265-0006" for r in cw_rows)
    assert all(
        r["fr_60day_doc_number"] == "2026-00303" and r["fr_60day_docket"] == "EAC-2026-0001"
        for r in cw_rows
    )
    assert all(
        r["fr_30day_doc_number"] == "2026-07930" and r["fr_30day_docket"] == "EAC-2026-0166"
        for r in cw_rows
    )

    with (ROOT / "sources" / "survey_lists.csv").open(encoding="utf-8") as fh:
        ended_2024 = {r["question"] for r in csv.DictReader(fh) if r["last_year"] == "2024"}
    assert ended_2024 <= set(by_col)

    # 2. Verify federal_election_authority_anchors.csv covers all required RefSpec anchors
    an_path = ROOT / "sources" / "federal_election_authority_anchors.csv"
    with an_path.open(encoding="utf-8") as fh:
        an_rows = list(csv.DictReader(fh))
    anchor_ids = [r["anchor_id"] for r in an_rows]
    assert len(anchor_ids) == len(set(anchor_ids)) >= 20
    by_id = {r["anchor_id"]: r for r in an_rows}
    required_ids = {
        "omb:3265-0006",
        "omb:3265-0015",
        "omb:0607-0466",
        "omb:0607-0585",
        "agency:election-assistance-commission",
        "agency:federal-election-commission",
        "agency:postal-service",
        "agency:census-bureau",
        "agency:justice-department",
        "component:CISA",
        "law:107-252",
        "law:103-31",
        "law:109-246",
        "law:117-328",
        "usc:52-20901",
        "usc:52-20501",
        "usc:52-10101",
        "usc:3-1",
    }
    assert required_ids <= set(by_id)
    assert by_id["component:CISA"]["refspec_iri"] == "urn:ref:federal-hierarchy-org:500044551"


def test_eac_noc_and_eco_jsonapi_raw_table_and_sql_transforms() -> None:
    noc_contract = json.loads(
        (ROOT / "sources" / "eac_notices_of_clarification.json").read_text(encoding="utf-8")
    )
    noc_read = noc_contract["servers"][0]["customProperties"][0]["value"]
    noc_payload = [
        {
            "drupal_internal__nid": 58936,
            "title": "NOC 07-01",
            "field_date_noc": "2007-07-17",
            "field_year_noc": "2007-01-01",
            "field_noc_topic": {
                "value": "Timely Submission of Manufacturer's Application",
                "format": "basic_html_new",
                "processed": "<p>Timely Submission of Manufacturer&#039;s Application</p>\n",
            },
            "field_description": {
                "value": "The EAC finds that Section 4.3 applies.",
                "format": "plain_text",
                "processed": "<p>The EAC finds that Section 4.3 applies.</p>\n",
            },
            "field_section_of_cert_manual": "4.3",
            "field_section_of_vstl": "N/A",
            "path": {"alias": "/noc-07-01", "pid": 15001, "langcode": "en"},
        }
    ]
    noc_raw = read.raw_table("eac_noc", noc_read, json.dumps(noc_payload).encode())
    assert noc_raw.num_rows == 1

    eco_contract = json.loads(
        (ROOT / "sources" / "eac_engineering_change_orders.json").read_text(encoding="utf-8")
    )
    eco_read = eco_contract["servers"][0]["customProperties"][0]["value"]
    eco_payload = [
        {
            "drupal_internal__nid": 59841,
            "title": "DVS-100601",
            "field_manufacturer": "Dominion Voting Systems Corp",
            "field_testing_lab": "Pro V&V",
            "field_date_submitted_by_manufact": "0023-07-17",
            "field_date_approved_by_vstl": "1969-12-31",
            "field_date_approved_by_eac": "2020-04-13",
            "field_eac_approver": "Jerome Lovato",
            "field_impacted_device_system": {
                "value": "ImageCast Central - D-Suite 5.5",
                "format": "plain_text",
                "processed": "<p>ImageCast Central - D-Suite 5.5</p>\n",
            },
            "field_short_description_of_chang": {
                "value": "Added scanner (Canon DR-G2140).",
                "format": "plain_text",
                "processed": "<p>Added scanner (Canon DR-G2140).</p>\n",
            },
            "path": {
                "alias": "/voting-equipment/engineering-change-orders/dvs-100601",
                "pid": 3986,
                "langcode": "en",
            },
        }
    ]
    eco_raw = read.raw_table("eac_eco", eco_read, json.dumps(eco_payload).encode())
    assert eco_raw.num_rows == 1

    # Verify regex extraction logic in DuckDB (using regexp_extract equivalent for 1-based match)
    con = duckdb.connect()
    try:
        con.register("noc_raw", noc_raw)
        row = con.execute(
            """
            SELECT
                coalesce(
                    nullif(
                        regexp_extract(field_noc_topic, '^\\{''value'': ''(.*?)'', ''format'':', 1),
                        ''
                    ),
                    nullif(
                        regexp_extract(field_noc_topic, '^\\{''value'': "(.*?)", ''format'':', 1),
                        ''
                    )
                ) AS noc_topic,
                'https://www.eac.gov'
                    || regexp_extract(path, '''alias'': ''(/[^'']+)''', 1) AS eac_url
            FROM noc_raw
            """
        ).fetchall()[0]
        assert row[0] == "Timely Submission of Manufacturer's Application"
        assert row[1] == "https://www.eac.gov/noc-07-01"

        con.register("eco_raw", eco_raw)
        eco_row = con.execute(
            """
            SELECT
                CASE WHEN left(field_date_submitted_by_manufact, 4) <> '1969'
                     THEN left(field_date_submitted_by_manufact, 10) END AS submitted_date,
                CASE WHEN left(field_date_approved_by_vstl, 4) <> '1969'
                     THEN left(field_date_approved_by_vstl, 10) END AS vstl_approved_date,
                'https://www.eac.gov'
                    || regexp_extract(path, '''alias'': ''(/[^'']+)''', 1) AS eac_url
            FROM eco_raw
            """
        ).fetchall()[0]
        # Preserves as-filed typo date 0023-07-17; clears 1969 placeholder to NULL
        assert eco_row[0] == "0023-07-17"
        assert eco_row[1] is None
        expected_eco = "https://www.eac.gov/voting-equipment/engineering-change-orders/dvs-100601"
        assert eco_row[2] == expected_eco
    finally:
        con.close()


def test_wave3c_contracts_plan_and_execute_in_docspec(tmp_path: Path) -> None:
    """Verify all 6 Wave 3C contracts pass ddk check and execute cleanly in DocSpec (tmp copy)."""
    (tmp_path / "sources").mkdir()
    for stem in WAVE3C_CONTRACTS:
        shutil.copy2(ROOT / "sources" / f"{stem}.json", tmp_path / "sources" / f"{stem}.json")
    for csv_name in ("eac_eavs_2026_crosswalk.csv", "federal_election_authority_anchors.csv"):
        shutil.copy2(ROOT / "sources" / csv_name, tmp_path / "sources" / csv_name)
    shutil.copytree(ROOT / "shared", tmp_path / "shared")
    shutil.copytree(ROOT / "functions", tmp_path / "functions")
    for meta_file in ("pyproject.toml", "uv.lock"):
        shutil.copy2(ROOT / meta_file, tmp_path / meta_file)

    proj = json.loads((ROOT / "project.ddk.json").read_text(encoding="utf-8"))
    proj["artifacts"] = {
        stem.replace("_", "-"): {
            "kind": "dataset",
            "path": f"sources/{stem}.json",
            "object": stem,
            "catalogId": f"urn:dad-data:dataset:{stem}",
            "role": "source_record",
            "origin": "publisher",
        }
        for stem in WAVE3C_CONTRACTS
    }
    proj_path = tmp_path / "project.ddk.json"
    proj_path.write_text(json.dumps(proj), encoding="utf-8")

    report = check_project(proj_path)
    failed = [c for c in report["checks"] if c["status"] != "passed"]
    assert report["decision"] == "passed", f"ddk check failed on Wave 3C contracts: {failed}"

    inventory = load_project(proj_path)
    tables = plan_tables(inventory)
    assert {t.name for t in tables} == set(WAVE3C_CONTRACTS)

    # Build raw text-column Parquet inputs matching read.py output for each contract
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()

    def _write_raw(name: str, tbl: pa.Table) -> Path:
        p = raw_dir / f"{name}.parquet"
        pq.write_table(tbl, p)
        return p

    cw_raw = read.raw_table(
        "eac_eavs_2026_crosswalk.csv",
        {"format": "csv"},
        (ROOT / "sources" / "eac_eavs_2026_crosswalk.csv").read_bytes(),
    )
    an_raw = read.raw_table(
        "federal_election_authority_anchors.csv",
        {"format": "csv"},
        (ROOT / "sources" / "federal_election_authority_anchors.csv").read_bytes(),
    )
    noc_contract = json.loads(
        (ROOT / "sources" / "eac_notices_of_clarification.json").read_text(encoding="utf-8")
    )
    noc_read = noc_contract["servers"][0]["customProperties"][0]["value"]
    noc_raw = read.raw_table(
        "eac_noc",
        noc_read,
        json.dumps(
            [
                {
                    "drupal_internal__nid": 58936 + i,
                    "title": f"NOC 07-{i + 1:02d}",
                    "field_date_noc": "2007-07-17",
                    "field_year_noc": "2007-01-01",
                    "field_noc_topic": {
                        "value": f"Topic {i + 1}",
                        "format": "basic_html_new",
                        "processed": f"<p>Topic {i + 1}</p>\n",
                    },
                    "field_description": {
                        "value": "Section 4.3 applies.",
                        "format": "plain_text",
                        "processed": "<p>Section 4.3 applies.</p>\n",
                    },
                    "field_section_of_cert_manual": "4.3",
                    "field_section_of_vstl": "N/A",
                    "path": {"alias": f"/noc-07-{i + 1:02d}", "pid": 15000 + i, "langcode": "en"},
                }
                for i in range(21)
            ]
        ).encode(),
    )
    eco_contract = json.loads(
        (ROOT / "sources" / "eac_engineering_change_orders.json").read_text(encoding="utf-8")
    )
    eco_read = eco_contract["servers"][0]["customProperties"][0]["value"]
    eco_raw = read.raw_table(
        "eac_eco",
        eco_read,
        json.dumps(
            [
                {
                    "drupal_internal__nid": 59841 + i,
                    "title": f"DVS-{100600 + i}",
                    "field_manufacturer": "Dominion Voting Systems Corp",
                    "field_testing_lab": "Pro V&V",
                    "field_date_submitted_by_manufact": "0023-07-17" if i == 0 else "2020-01-10",
                    "field_date_approved_by_vstl": "1969-12-31" if i == 0 else "2020-04-08",
                    "field_date_approved_by_eac": "2020-04-13",
                    "field_eac_approver": "Jerome Lovato",
                    "field_impacted_device_system": {
                        "value": "ImageCast Central",
                        "format": "plain_text",
                        "processed": "<p>ImageCast Central</p>\n",
                    },
                    "field_short_description_of_chang": {
                        "value": "Added scanner.",
                        "format": "plain_text",
                        "processed": "<p>Added scanner.</p>\n",
                    },
                    "path": {
                        "alias": f"/voting-equipment/engineering-change-orders/dvs-{100600 + i}",
                        "pid": 3986 + i,
                        "langcode": "en",
                    },
                }
                for i in range(205)
            ]
        ).encode(),
    )
    cisa_raw = pa.table(
        {
            "geo_grain": ["county"] * 3235,
            "geo_code": [f"{i:05d}" for i in range(3235)],
            "state_abbr": ["AL"] * 3235,
            "county_fips_2022": [f"{i:05d}" for i in range(3235)],
            "jurisdiction_name": [f"COUNTY {i}" for i in range(3235)],
            "dotgov_domain_count": ["1"] * 3235,
            "has_dotgov_registration": ["true"] * 3235,
            "election_keyword_domain_count": ["0"] * 3235,
            "security_contact_configured_count": ["1"] * 3235,
            "sample_domains": ["example.gov"] * 3235,
            "primary_match_tier": ["county_exact"] * 3235,
            "registration_scope_label": [CISA_SCOPE_LABEL] * 3235,
            "observed_at": ["2026-12-24"] * 3235,
        }
    )
    os_states = [f"{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(52)]
    os_states = [s if s != "US" else "ZZ" for s in os_states]
    openstates_raw = pa.table(
        {
            "state_abbr": os_states,
            "active_state_officials_count": ["100"] * 52,
            "active_legislators_count": ["95"] * 52,
            "active_executives_count": ["5"] * 52,
            "state_committees_count": ["40"] * 52,
            "election_committees_count": ["2"] * 52,
            "election_committee_names": ["Elections"] * 52,
            "election_committee_ocd_ids": ["ocd-organization/1"] * 52,
            "source_release_id": ["test-rel"] * 52,
        }
    )
    raw_map = {
        "eac_eavs_2026_crosswalk": [_write_raw("cw", cw_raw)],
        "federal_election_authority_anchors": [_write_raw("an", an_raw)],
        "eac_notices_of_clarification": [_write_raw("noc", noc_raw)],
        "eac_engineering_change_orders": [_write_raw("eco", eco_raw)],
        "federated_cisa_dotgov_coverage": [_write_raw("cisa", cisa_raw)],
        "federated_openstates_summary": [_write_raw("os", openstates_raw)],
    }
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job, declaration = write_job(inventory, tables, raw_map, out_dir)
    assert len(job["steps"]) == len(WAVE3C_CONTRACTS)
    assert len(declaration["qualityQueries"]) >= len(WAVE3C_CONTRACTS)

    docspec_bin = shutil.which("docspec")
    if not docspec_bin:
        candidate = Path.home() / ".cargo" / "bin" / "docspec"
        docspec_bin = str(candidate) if candidate.is_file() else None
    if not docspec_bin:
        pytest.skip("docspec binary not available")

    for out_spec in job["outputs"]:
        Path(out_spec["path"]).parent.mkdir(parents=True, exist_ok=True)
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")
    res = subprocess.run(
        [docspec_bin, "--limits", str(ROOT / "limits.json"), "job", "--spec", str(job_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"docspec failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"

    outputs = {o["name"]: Path(o["path"]) for o in job["outputs"]}
    assert pq.read_table(outputs["eac_eavs_2026_crosswalk"]).num_rows == 12
    assert pq.read_table(outputs["federal_election_authority_anchors"]).num_rows == 30
    noc_out = pq.read_table(outputs["eac_notices_of_clarification"]).to_pylist()
    assert len(noc_out) == 21
    assert noc_out[0]["noc_topic"] == "Topic 1"
    assert noc_out[0]["noc_summary"] == "Section 4.3 applies."
    assert noc_out[0]["eac_url"] == "https://www.eac.gov/noc-07-01"
    eco_out = pq.read_table(outputs["eac_engineering_change_orders"]).to_pylist()
    assert len(eco_out) == 205
    assert eco_out[0]["submitted_date"] == "0023-07-17"
    assert eco_out[0]["vstl_approved_date"] is None
    assert eco_out[0]["impacted_system"] == "ImageCast Central"
    assert eco_out[0]["change_summary"] == "Added scanner."
    assert pq.read_table(outputs["federated_cisa_dotgov_coverage"]).num_rows == 3235
    assert pq.read_table(outputs["federated_openstates_summary"]).num_rows == 52
