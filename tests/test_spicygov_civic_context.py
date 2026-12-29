"""Wave 3C Stream dd-gi9y tests: SpicyGov CISA .gov, OpenStates, and prose-only citation bridge.

Covers:
- Prose-only statutory/case citation extractor (`extract_prose_citations`): `upstream_errata.csv`
  fail-closed rejection, 0 hits on `EAVS_TIME_SERIES_2004_2024`, `spicy_docs_citations`
  `107-public-252` -> `107-252` normalization & RefSpec admission vs state `278-public-2019`
  rejection, state governor EO rejection, unconditional federal kinds, dropped kinds,
  `truncated=True` fail-closed refusal, and exact per-table column allowlists.
- SpicyGov CISA .gov & OpenStates builders: `@` PII leak guard, plain-English copy guard, 5 MiB
  size cap, Carson City NV consolidated-city match + James City County VA protection, MO suburb
  exclusion, NE/WI VCU ambiguity exclusion, US/retired filtering, and byte-identical builds.
- ODCS v3.2.0 schema, PK, mirror-key, zero-leak, `ddk check`, and DocSpec execution checks for
  `federated_cisa_dotgov_coverage` and `federated_openstates_summary`.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from ddk.contract_run import plan_tables, write_job
from ddk.core import check_project, load_project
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

SPICYGOV_CONTRACTS = (
    "federated_cisa_dotgov_coverage",
    "federated_openstates_summary",
)


# ---------------------------------------------------------------------------
# 1. Prose-only citation bridge negative controls & RefSpec normalization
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
    blocked_keys = {"177", "202", "278-2019", "278-public-2019", "999-999"}
    assert all(h.canonical_key not in blocked_keys for h in with_refspec.hits)
    assert with_refspec.dropped_unverified_count == 4


def test_prose_citations_normalizes_spicy_docs_public_law_selector_format() -> None:
    """P1 regression: `spicy_docs_citations` emits `107-public-252`; RefSpec keys `107-252`."""
    allowlist = RefSpecCitationAllowlist(
        executive_orders=frozenset({"14215"}),
        public_laws=frozenset({"107-252", "103-31"}),
    )

    def _spicy_docs_like_extractor(_fields: dict[str, str]):
        return (
            [
                RawCitationCandidate(
                    "summary_excerpt", "public_law", "107-public-252", "Public Law 107-252"
                ),
                RawCitationCandidate(
                    "summary_excerpt", "public_law", "278-public-2019", "278-public-2019"
                ),
            ],
            False,
            "spicy_docs_citations",
        )

    batch = extract_prose_citations(
        "purcell_litigation_cases",
        [{"case_uid": "dd:pl", "summary_excerpt": "Public Law 107-252 and state 278-public-2019"}],
        refspec_allowlist=allowlist,
        row_key_field="case_uid",
        extractor=_spicy_docs_like_extractor,
    )
    assert len(batch.hits) == 1
    hit = batch.hits[0]
    assert (hit.kind, hit.canonical_key, hit.refspec_verified) == ("public_law", "107-252", True)
    assert batch.dropped_unverified_count == 1
    assert batch.backend == "spicy_docs_citations"


def test_prose_citations_enforces_exact_table_column_allowlists_and_truncation_guard() -> None:
    assert set(PROSE_TABLE_COLUMN_ALLOWLIST) == {
        "purcell_litigation_cases",
        "scotus_shadow_docket_elections",
        "courtlistener_purcell_citations",
    }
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

    with pytest.raises(ValueError, match="PROSE_TABLE_COLUMN_ALLOWLIST"):
        extract_prose_citations("unknown_table", [{"text": "52 U.S.C. 10301"}])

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
# 2. CISA .gov & OpenStates builder guards + offline DI builds
# ---------------------------------------------------------------------------


def test_cisa_copy_guard_pii_guard_and_size_cap(tmp_path: Path) -> None:
    assert_plain_english_cisa_copy(CISA_SCOPE_LABEL, "ok")
    for bad in FORBIDDEN_EVALUATIVE_PHRASES:
        with pytest.raises(ValueError, match="forbidden evaluative phrase"):
            assert_plain_english_cisa_copy(f"{CISA_SCOPE_LABEL} ({bad})", "bad")
    with pytest.raises(ValueError, match="must explicitly state"):
        assert_plain_english_cisa_copy("Some generic government domain text", "missing")

    leaked = pa.table({"domain_name": ["clerk.gov"], "sample_domains": ["clerk@county.gov"]})
    with pytest.raises(ValueError, match="@"):
        assert_zero_email_pii(leaked, "test_table")

    big = tmp_path / "oversized.parquet"
    big.write_bytes(b"x" * 2048)
    with pytest.raises(ValueError, match="exceeds"):
        assert_parquet_size_cap(big, max_bytes=1024)


def test_build_cisa_dotgov_coverage_offline_di_and_ambiguity_guards(tmp_path: Path) -> None:
    cisa_path = tmp_path / "cisa.parquet"
    counties_path = tmp_path / "counties.parquet"
    vcu_path = tmp_path / "vcu.parquet"

    cisa_rows = [
        ("autaugacountyal.gov", "County", "Autauga County Commission", "Prattville", "AL", True),
        (
            "autaugavotes.gov",
            "County",
            "Autauga County Board of Elections",
            "Prattville",
            "AL",
            False,
        ),
        ("denvergov.gov", "County", "City and County of Denver", "Denver", "CO", True),
        ("stlouis-mo.gov", "City", "City of St. Louis", "St. Louis", "MO", True),
        ("cityofcharlack.gov", "City", "City of Charlack", "Saint Louis", "MO", True),
        ("bedfordva.gov", "City", "Town of Bedford", "Bedford", "VA", True),
        ("carsoncity.gov", "County", "City of Carson City", "Carson City", "NV", True),
        ("jamescitycountyva.gov", "County", "James City County", "Williamsburg", "VA", True),
        ("bethel-ct.gov", "City", "Town of Bethel", "Bethel", "CT", True),
        ("altonnh.gov", "City", "Town of Alton", "Alton", "NH", False),
        ("manchesternh.gov", "City", "City of Manchester", "Manchester", "NH", True),
        ("ci.verona.wi.gov", "City", "City of Verona", "Verona", "WI", True),
        ("madisonpolicewi.gov", "City", "Madison Police Department", "Madison", "WI", True),
    ]
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "domain_name": d,
                    "domain_type_raw": t,
                    "organization_name": org,
                    "city": city,
                    "state": st,
                    "has_security_contact_email": sec,
                    "observed_at": "2026-12-24T08:16:56Z",
                }
                for d, t, org, city, st, sec in cisa_rows
            ]
        ),
        cisa_path,
    )
    county_rows = [
        ("01001", "AL", "AUTAUGA COUNTY"),
        ("08031", "CO", "DENVER COUNTY"),
        ("29510", "MO", "ST. LOUIS CITY"),
        ("51019", "VA", "BEDFORD COUNTY"),
        ("32510", "NV", "CARSON CITY"),
        ("51095", "VA", "JAMES CITY COUNTY"),
        ("09110", "CT", "CAPITOL PLANNING REGION"),
    ]
    pq.write_table(
        pa.Table.from_pylist(
            [
                {"county_fips_2022": fips, "State_Abbr": st, "county_name": name}
                for fips, st, name in county_rows
            ]
        ),
        counties_path,
    )
    vcu_rows = [
        ("0900104720", "CT", "BETHEL TOWN", "BETHEL", "09190"),
        ("3300101060", "NH", "ALTON 00", "ALTON", "33001"),
        ("3301145140-00", "NH", "MANCHESTER 00", "MANCHESTER", "33011"),
        ("3301145140-01", "NH", "MANCHESTER 01", "MANCHESTER", "33011"),
        ("5502582600", "WI", "CITY OF VERONA", "VERONA", "55025"),
        ("5502582625", "WI", "TOWN OF VERONA", "VERONA", "55025"),
        ("5502548000", "WI", "CITY OF MADISON", "MADISON", "55025"),
        ("5502548025", "WI", "TOWN OF MADISON", "MADISON", "55025"),
    ]
    pq.write_table(
        pa.Table.from_pylist(
            [
                {
                    "canonical_geo_id": gid,
                    "State_Abbr": st,
                    "Jurisdiction_Name": jname,
                    "normalized_muni_name": mname,
                    "county_fips_2022": cfips,
                    "is_sub_county_vcu": True,
                }
                for gid, st, jname, mname, cfips in vcu_rows
            ]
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
    assert art1.sha256 == art2.sha256
    assert art1.metrics["email_at_chars"] == 0

    rows = {(r["geo_grain"], r["geo_code"]): r for r in pq.read_table(out1).to_pylist()}
    assert rows[("county", "01001")]["dotgov_domain_count"] == 2
    assert rows[("county", "01001")]["election_keyword_domain_count"] == 1
    assert rows[("county", "08031")]["dotgov_domain_count"] == 1
    # St. Louis City matches ONLY stlouis-mo.gov, not MO suburb cityofcharlack.gov
    assert rows[("county", "29510")]["sample_domains"] == "stlouis-mo.gov"
    assert rows[("county", "29510")]["primary_match_tier"] == "independent_city"
    # Carson City NV (County-typed "City of Carson City") matches 32510 cleanly
    assert rows[("county", "32510")]["sample_domains"] == "carsoncity.gov"
    assert rows[("county", "32510")]["primary_match_tier"] == "independent_city"
    # James City County VA stays county_exact with zero collision
    assert rows[("county", "51095")]["sample_domains"] == "jamescitycountyva.gov"
    assert rows[("county", "51095")]["primary_match_tier"] == "county_exact"
    # CT planning region has 0 county .gov domains; Bethel matches at vcu_muni
    assert rows[("county", "09110")]["dotgov_domain_count"] == 0
    assert rows[("vcu_muni", "0900104720")]["sample_domains"] == "bethel-ct.gov"
    # NH Alton matched; multi-ward NH Manchester excluded
    assert rows[("vcu_muni", "3300101060")]["sample_domains"] == "altonnh.gov"
    assert ("vcu_muni", "3301145140-00") not in rows
    # WI explicit "City of Verona" matches; untyped "Madison Police Department" excluded
    assert rows[("vcu_muni", "5502582600")]["sample_domains"] == "ci.verona.wi.gov"
    assert ("vcu_muni", "5502548000") not in rows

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
# 3. SpicyGov ODCS v3.2.0 contracts: mirror keys, copy, DDK & DocSpec checks
# ---------------------------------------------------------------------------


def test_spicygov_odcs_contracts_ddk_check_and_docspec_execution(tmp_path: Path) -> None:
    home_leak_re = re.compile(r"(/" + r"Users/|/" + r"home/|" + chr(126) + r"/)")
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

    (tmp_path / "sources").mkdir()
    for stem in SPICYGOV_CONTRACTS:
        src = ROOT / "sources" / f"{stem}.json"
        raw_text = src.read_text(encoding="utf-8")
        assert not home_leak_re.search(raw_text)
        assert not email_re.search(raw_text)
        doc = json.loads(raw_text)
        assert doc["apiVersion"] == "v3.2.0"
        assert doc["id"] == f"urn:dad-data:contract:{stem}"
        cfg = doc["servers"][0]["customProperties"][0]["value"]
        assert cfg["by_hand"] is True
        m = read.MIRROR_KEY_RE.fullmatch(cfg["mirror_key"])
        assert m is not None and m.group(1) == cfg["sha256"]
        if stem == "federated_cisa_dotgov_coverage":
            assert_plain_english_cisa_copy(
                f"{doc['description']['purpose']} {doc['description']['limitations']}", stem
            )
        shutil.copy2(src, tmp_path / "sources" / f"{stem}.json")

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
        for stem in SPICYGOV_CONTRACTS
    }
    proj_path = tmp_path / "project.ddk.json"
    proj_path.write_text(json.dumps(proj), encoding="utf-8")

    report = check_project(proj_path)
    assert report["decision"] == "passed", [c for c in report["checks"] if c["status"] != "passed"]
    inventory = load_project(proj_path)
    tables = plan_tables(inventory)

    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    cisa_p = raw_dir / "cisa.parquet"
    pq.write_table(
        pa.table(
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
        ),
        cisa_p,
    )
    os_states = [f"{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(52)]
    os_states = [s if s != "US" else "ZZ" for s in os_states]
    os_p = raw_dir / "os.parquet"
    pq.write_table(
        pa.table(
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
        ),
        os_p,
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job, _ = write_job(
        inventory,
        tables,
        {
            "federated_cisa_dotgov_coverage": [cisa_p],
            "federated_openstates_summary": [os_p],
        },
        out_dir,
    )
    docspec_bin = shutil.which("docspec") or str(Path.home() / ".cargo" / "bin" / "docspec")
    if not Path(docspec_bin).is_file():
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
    assert res.returncode == 0, f"docspec failed:\n{res.stdout}\n{res.stderr}"
    outputs = {o["name"]: Path(o["path"]) for o in job["outputs"]}
    assert pq.read_table(outputs["federated_cisa_dotgov_coverage"]).num_rows == 3235
    assert pq.read_table(outputs["federated_openstates_summary"]).num_rows == 52
