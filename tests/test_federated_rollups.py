"""Pure-offline DI unit, contract, and planted negative-control tests for Wave 3B federated rollups."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import sys
from typing import Any

from ddk.contract_run import plan_tables
from ddk.core import check_project, load_project
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS_R2 = ROOT / "tools" / "r2_silver_intake"
if str(TOOLS_R2) not in sys.path:
    sys.path.insert(0, str(TOOLS_R2))

from r2_silver_intake.cli import build_federated_rollups as bfr
from r2_silver_intake.cli.federated_rollup_schemas import (
    FEC_MIRROR_NAME,
    FEC_SUMMARY_SCHEMA,
    FJC_JUDGES_SCHEMA,
    FJC_MIRROR_NAME,
    FORBIDDEN_UPSTREAM_DATASETS,
    IRS_FINANCE_SCHEMA,
    IRS_MIRROR_NAME,
    MIRROR_KEY_RE,
    PUBLIC_DOMAIN_LICENSE,
    FederatedRollupError,
    assert_zero_pii_columns,
    find_forbidden_pii_columns,
    map_fjc_court,
)


def _write_pq(path: Path, data: dict[str, list[Any]], schema: pa.Schema | None = None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    tbl = pa.table(data, schema=schema) if schema is not None else pa.table(data)
    pq.write_table(tbl, path)
    return str(path)


def _sample_catalog() -> dict[str, Any]:
    return {
        "id": "urn:spicy-regs:catalog:public",
        "versions": [
            {"id": "v:fec-er", "dataset": "fec-election-results"},
            {"id": "v:fec-ie", "dataset": "fec-independent-expenditures"},
            {"id": "v:irs-990", "dataset": "irs990-filings"},
            {"id": "v:irs-off", "dataset": "irs990-officers"},
            {"id": "v:irs-dir", "dataset": "irs527-directors"},
            {"id": "v:scdb", "dataset": "scdb-cases"},
            {"id": "v:scdb-votes", "dataset": "scdb-justice-votes"},
            {"id": "v:broken-bare", "dataset": "fjc-courts"},
        ],
        "representations": [
            {
                "version": "v:fec-er",
                "location": "https://data.spicygov.ai/generations/fec/fec_er.parquet",
            },
            {
                "version": "v:fec-ie",
                "location": "https://data.spicygov.ai",
                "members": [
                    {"path": "https://data.spicygov.ai/generations/fec/ie_0.parquet"},
                    {"path": "/generations/fec/ie_1.parquet"},
                ],
            },
            {
                "version": "v:irs-990",
                "location": "https://data.spicygov.ai",
                "members": [
                    {"path": f"generations/irs990/yr={yr}/part-000000.parquet"}
                    for yr in range(2019, 2027)
                ],
            },
            {
                "version": "v:irs-off",
                "location": "https://data.spicygov.ai",
                "members": [{"path": "https://data.spicygov.ai/officers.parquet"}],
            },
            {"version": "v:irs-dir", "location": "https://data.spicygov.ai/directors.parquet"},
            {"version": "v:scdb", "location": "https://data.spicygov.ai/scdb_cases.parquet"},
            {"version": "v:scdb-votes", "location": "https://data.spicygov.ai/scdb_votes.parquet"},
            {"version": "v:broken-bare", "location": "https://data.spicygov.ai", "members": []},
        ],
    }


def _make_fec_fixtures(tmp_path: Path) -> dict[str, list[str]]:
    d = tmp_path / "fec"
    er = _write_pq(
        d / "er.parquet",
        {
            "source_cycle": [2024, 2024, 2024, 2022, 2022, 2022],
            "state": ["PA", "PA", "PA", "PA", "PA", "PA"],
            "office": ["president", "president", "president", "house", "house", "house"],
            "district": ["P", "P", "P", "07", "07", "07"],
            "seat_term": [
                "not_applicable",
                "not_applicable",
                "not_applicable",
                "full",
                "full",
                "full",
            ],
            "stage": ["general", "general", "general", "general", "general", "primary"],
            "row_kind": [
                "candidate",
                "candidate",
                "candidate",
                "candidate",
                "candidate",
                "candidate",
            ],
            "vote_basis": [
                "ballot_line",
                "ballot_line",
                "electoral_vote",  # Must NOT be summed into popular votes!
                "ballot_line",
                "combined_party_witness",  # Must NOT double-count ballot_line!
                "ballot_line",  # Primary stage excluded!
            ],
            "candidate_id": [
                "P00003392",
                "P80001571",
                "P80001571",
                "H8PA07011",
                "H8PA07011",
                "H8PA07011",
            ],
            "candidate_name": ["Cand A", "Cand B", "Cand B", "House A", "House A", "House A"],
            "votes": [3400000, 3500000, 19, 180000, 180000, 45000],
        },
    )
    # Two shards mimicking live sharded fec-independent-expenditures + planted PII columns.
    ie_0 = _write_pq(
        d / "ie_shard_0.parquet",
        {
            "source_cycle": [2024, 2024],
            "candidate_election_year": ["2024", "2024"],
            "dissemination_date": [date(2024, 10, 1), date(2024, 10, 5)],
            "expenditure_date": [date(2024, 10, 1), date(2024, 10, 5)],
            "candidate_office": ["P", "H"],
            "candidate_state": ["PA", "PA"],
            "candidate_district": ["00", "7"],
            "support_oppose_code": ["S", "O"],
            "amount": [500000.0, 125000.0],
            "spender_native_id": ["C00111111", "C00222222"],
            "payee_street1": ["123 Main St", "456 Oak Ave"],
            "payee_first_name": ["Alice", "Bob"],
            "payee_last_name": ["Vendor", "Media"],
            "completing_first_name": ["Pat", "Sam"],
            "completing_last_name": ["Filer", "Clerk"],
        },
    )
    ie_1 = _write_pq(
        d / "ie_shard_1.parquet",
        {
            "source_cycle": [2024],
            "candidate_election_year": ["2024"],
            "dissemination_date": [date(2024, 10, 15)],
            "expenditure_date": [date(2024, 10, 15)],
            "candidate_office": ["P"],
            "candidate_state": [""],  # Nationwide presidential IE -> normalized to 'US'
            "candidate_district": ["00"],
            "support_oppose_code": ["S"],
            "amount": [150000000.0],  # Triggers ie_has_extreme_outlier_filing=True
            "spender_native_id": ["C00333333"],
            "payee_street1": ["789 Pine Rd"],
            "payee_first_name": ["Chris"],
            "payee_last_name": ["Payee"],
            "completing_first_name": ["Alex"],
            "completing_last_name": ["Sign"],
        },
    )
    ec = _write_pq(
        d / "ec.parquet",
        {
            "source_cycle": [2024],
            "candidate_state": ["PA"],
            "candidate_office": ["P"],
            "candidate_district": ["00"],
            "allocated_candidate_amount": [40000.0],
            "amount": [80000.0],
            "payee_street": ["999 Broadcast Way"],
            "payee_name": ["TV Station LLC"],
        },
    )
    cm = _write_pq(
        d / "cm.parquet",
        {
            "committee_id": ["C00111111", "C00222222"],
            "state": ["PA", "PA"],
            "treasurer_name": ["Jane Treasurer", "John Treasurer"],
            "cycles": [[2022, 2024], [2024]],
        },
    )
    fp = _write_pq(
        d / "fp.parquet",
        {
            "source_cycle": [2024, 2024, 2024],
            "entity_kind": ["candidate", "committee", "candidate"],
            "entity_id": ["H4PA07099", "C00111111", "H4PA07099"],
            "selection_status": ["selected", "selected", "ambiguous"],
            "receipts": ["900000.0", "2500000.0", "9999999.0"],
            "disbursements": ["850000.0", "2100000.0", "9999999.0"],
        },
    )
    osp = _write_pq(
        d / "osp.parquet",
        {
            "source_cycle": [2024],
            "candidate_id": ["P00003392"],
            "support_oppose": ["O"],
            "total": ["1200000.0"],
        },
    )
    # Multi-committee legal matter M-1 (2 committees in PA share the same matter_id):
    # fines and audit findings MUST NOT double-count!
    lm = _write_pq(
        d / "lm.parquet",
        {
            "matter_id": ["M-1", "M-1"],
            "committee_id": ["C00111111", "C00222222"],
            "reported_cycle": [2024, 2024],
            "report_year": [2024, 2024],
            "final_determination_amount": [15000.0, 15000.0],
            "payment_amount": [15000.0, 15000.0],
        },
    )
    af = _write_pq(
        d / "af.parquet",
        {"matter_id": ["M-1"], "finding_kind": ["reported_audit_category"]},
    )
    return {
        "fec-election-results": [er],
        "fec-independent-expenditures": [ie_0, ie_1],
        "fec-electioneering-communications": [ec],
        "fec-committees": [cm],
        "fec-financial-profiles": [fp],
        "fec-outside-spending-profiles": [osp],
        "fec-legal-matters": [lm],
        "fec-audit-findings": [af],
    }


def _make_irs_fixtures(tmp_path: Path) -> dict[str, list[str]]:
    d = tmp_path / "irs"
    # Includes anchor EINs, curated W24 civic org, AND planted non-election EINs (999999999, 888888888)
    # plus personal street/in_care_of_name/email/custodian/contact PII columns.
    bmf = _write_pq(
        d / "bmf.parquet",
        {
            "snapshot_date": [date(2026, 1, 1)] * 5,
            "ein": ["472158694", "383926408", "123456789", "999999999", "888888888"],
            "name": [
                "CENTER FOR TECHNOLOGY AND CIVIC LIFE",
                "DEMOCRACY FUND INC",
                "CITIZEN PARTICIPATION LEAGUE",
                "METROPOLITAN ART MUSEUM",
                "REGIONAL HOSPITAL SYSTEM",
            ],
            "in_care_of_name": ["% John Doe"] * 5,
            "street": ["100 Private St"] * 5,
            "state": ["IL", "DC", "OH", "NY", "TX"],
            "subsection_code": ["03", "03", "03", "03", "03"],
            "ntee_code": ["W20", "P20", "W24", "A20", "E21"],
            "tax_period": ["202412"] * 5,
            "revenue_amount": [29000000, 50000000, 1200000, 80000000, 900000000],
            "asset_amount": [15000000, 120000000, 500000, 400000000, 500000000],
        },
    )
    # Two shards of irs990-filings; CTCL has BOTH 2021 original and 2022 amended for tax_year 2020.
    # Planted non-election EIN 999999999 shares row group with anchor EIN (tests residual filter!).
    f990_0 = _write_pq(
        d / "f990_2021.parquet",
        {
            "filing_id": ["f-ctcl-2020-orig", "f-art-2020"],
            "ein": ["472158694", "999999999"],
            "organization_name": ["CTCL", "METROPOLITAN ART MUSEUM"],
            "return_type": ["990", "990"],
            "tax_year": ["2020", "2020"],
            "submission_year": [2021, 2021],
            "revenue_usd": [356251345, 80000000],
            "expenses_usd": [335429878, 70000000],
            "grants_paid_usd": [332090025, 5000000],
        },
    )
    f990_1 = _write_pq(
        d / "f990_2022.parquet",
        {
            "filing_id": ["f-ctcl-2020-amend", "f-civic-2021", "f-hosp-2021"],
            "ein": ["47-2158694", "123456789", "888888888"],
            "organization_name": ["CTCL", "CITIZEN PARTICIPATION LEAGUE", "REGIONAL HOSPITAL"],
            "return_type": ["990", "990", "990"],
            "tax_year": ["2020", "2021", "2021"],
            "submission_year": [2022, 2022, 2022],
            "revenue_usd": [356251345, 1200000, 900000000],
            "expenses_usd": [335429878, 1000000, 850000000],
            "grants_paid_usd": [332090669, 250000, 1000000],
        },
    )
    # Two shards of irs990-grants including native_entry_json PII + planted non-election grant rows.
    g990_0 = _write_pq(
        d / "g990_2021.parquet",
        {
            "filing_id": ["f-ctcl-2020-orig", "f-art-2020"],
            "ein": ["472158694", "999999999"],
            "submission_year": [2021, 2021],
            "cash_usd": [332090025, 5000000],
            "noncash_usd": [0, 0],
            "native_entry_json": ['{"secret":"drop"}', '{"secret":"drop"}'],
        },
    )
    g990_1 = _write_pq(
        d / "g990_2022.parquet",
        {
            "filing_id": ["f-ctcl-2020-amend", "f-civic-2021", "f-hosp-2021"],
            "ein": ["472158694", "123456789", "888888888"],
            "submission_year": [2022, 2022, 2022],
            "cash_usd": [332090669, 250000, 1000000],
            "noncash_usd": [0, 5000, 0],
            "native_entry_json": ['{"a":1}', '{"a":2}', '{"a":3}'],
        },
    )
    f8871 = _write_pq(
        d / "f8871.parquet",
        {
            "form_id_number": ["8871-1"],
            "ein": ["551234567"],
            "organization_name": ["STATE VOTER ACTION 527"],
            "mailing_address_1": ["100 Secret Ln"],
            "mailing_address_state": ["MI"],
            "business_address_state": ["MI"],
            "exempt_state": [""],
            "email_address": ["treasurer@example.org"],
            "custodian_name": ["Jane Custodian"],
            "contact_person_name": ["John Contact"],
        },
    )
    f8872 = _write_pq(
        d / "f8872.parquet",
        {
            "form_id_number": ["8872-1"],
            "ein": ["551234567"],
            "organization_name": ["STATE VOTER ACTION 527"],
            "period_begin_date": [date(2024, 1, 1)],
            "mailing_address_1": ["100 Secret Ln"],
            "mailing_address_state": ["MI"],
            "business_address_state": ["MI"],
            "email_address": ["treasurer@example.org"],
            "custodian_name": ["Jane Custodian"],
            "contact_person_name": ["John Contact"],
            "total_sched_a": [75000.0],
            "total_sched_b": [60000.0],
        },
    )
    # Plant non-election EIN 999999999 into 527 contributions & expenditures too -> MUST NOT LEAK!
    c527 = _write_pq(
        d / "c527.parquet",
        {
            "ein": ["551234567", "999999999"],
            "org_name": ["STATE VOTER ACTION 527", "METROPOLITAN ART MUSEUM"],
            "contributor_name": ["Private Donor", "Museum Donor"],
            "contributor_address_1": ["99 Donor St", "10 Gallery Blvd"],
            "contribution_date": [date(2024, 6, 1), date(2024, 6, 2)],
            "contribution_amount": [75000.0, 999999.0],
        },
    )
    e527 = _write_pq(
        d / "e527.parquet",
        {
            "ein": ["551234567", "999999999"],
            "org_name": ["STATE VOTER ACTION 527", "METROPOLITAN ART MUSEUM"],
            "recipient_name": ["Media Buyer", "Museum Vendor"],
            "recipient_address_1": ["88 Vendor St", "20 Gallery Blvd"],
            "expenditure_date": [date(2024, 10, 1), date(2024, 10, 2)],
            "expenditure_amount": [60000.0, 888888.0],
        },
    )
    return {
        "irs-eo-bmf": [bmf],
        "irs990-filings": [f990_0, f990_1],
        "irs990-grants": [g990_0, g990_1],
        "irs527-form8871": [f8871],
        "irs527-form8872": [f8872],
        "irs527-contributions": [c527],
        "irs527-expenditures": [e527],
    }


def _make_fjc_fixtures(tmp_path: Path) -> dict[str, list[str]]:
    d = tmp_path / "fjc"
    judges = _write_pq(
        d / "judges.parquet",
        {
            "nid": ["J1", "J2", "J3", "J4"],
            "first_name": ["Alice", "Bob", "Carol", "Dan"],
            "last_name": ["Judge", "Senior", "Reassigned", "Circuit"],
            "raw_fields_json": ["{}"] * 4,
        },
    )
    courts = _write_pq(
        d / "courts.parquet",
        {
            "court_label_id": ["c-ndca", "c-sdca", "c-9cir", "c-scotus", "c-old"],
            "court_type_raw": [
                "U.S. District Court",
                "U.S. District Court",
                "U.S. Court of Appeals",
                "Supreme Court",
                "U.S. Circuit Court (1801-1802)",
            ],
            "court_name_raw": [
                "U.S. District Court for the Northern District of California",
                "U.S. District Court for the Southern District of California",
                "U.S. Court of Appeals for the Ninth Circuit",
                "Supreme Court of the United States",
                "U.S. Circuit Court for the First Circuit",
            ],
        },
    )
    # J1 active Dem in CA; J2 senior Rep in CA (took senior status in 2024);
    # J3 reassigned in CA inheriting Dem party from prior presidential appointment;
    # J4 active Rep on 9th Circuit.
    appts = _write_pq(
        d / "appts.parquet",
        {
            "nid": ["J1", "J2", "J3", "J3", "J4"],
            "appointment_id": ["a1", "a2", "a3a", "a3b", "a4"],
            "court_label_id": ["c-ndca", "c-sdca", "c-ndca", "c-sdca", "c-9cir"],
            "appointing_president_party_raw": [
                "Democratic",
                "Republican",
                "Democratic",
                "None (reassignment)",
                "Republican",
            ],
            "reappointing_president_party_raw": ["", "", "", "", ""],
            "commission_date": [
                date(2020, 5, 1),
                date(2010, 3, 1),
                date(2015, 6, 1),
                date(2022, 1, 1),
                date(2018, 8, 1),
            ],
            "recess_appointment_date": [None, None, None, None, None],
            "raw_appointment_json": ["{}"] * 5,
        },
        schema=pa.schema(
            [
                ("nid", pa.string()),
                ("appointment_id", pa.string()),
                ("court_label_id", pa.string()),
                ("appointing_president_party_raw", pa.string()),
                ("reappointing_president_party_raw", pa.string()),
                ("commission_date", pa.date32()),
                ("recess_appointment_date", pa.date32()),
                ("raw_appointment_json", pa.string()),
            ]
        ),
    )
    terms = _write_pq(
        d / "terms.parquet",
        {
            "nid": ["J1", "J2", "J3", "J3", "J4"],
            "appointment_id": ["a1", "a2", "a3a", "a3b", "a4"],
            "court_label_id": ["c-ndca", "c-sdca", "c-ndca", "c-sdca", "c-9cir"],
            "senior_status_date": [None, date(2024, 6, 1), None, None, None],
            "termination_date": [None, None, date(2022, 1, 1), None, None],
            "vacancy_date": [None, None, None, None, None],
            "raw_service_json": ["{}"] * 5,
        },
        schema=pa.schema(
            [
                ("nid", pa.string()),
                ("appointment_id", pa.string()),
                ("court_label_id", pa.string()),
                ("senior_status_date", pa.date32()),
                ("termination_date", pa.date32()),
                ("vacancy_date", pa.date32()),
                ("raw_service_json", pa.string()),
            ]
        ),
    )
    return {
        "fjc-judges": [judges],
        "fjc-appointments": [appts],
        "fjc-courts": [courts],
        "fjc-service-terms": [terms],
    }


def test_catalog_resolves_single_location_and_sharded_members() -> None:
    cat = _sample_catalog()
    assert bfr.resolve_dataset_paths(cat, "fec-election-results") == [
        "https://data.spicygov.ai/generations/fec/fec_er.parquet"
    ]
    assert bfr.resolve_dataset_paths(cat, "fec-independent-expenditures") == [
        "https://data.spicygov.ai/generations/fec/ie_0.parquet",
        "https://data.spicygov.ai/generations/fec/ie_1.parquet",
    ]
    irs_shards = bfr.resolve_dataset_paths(cat, "irs990-filings")
    assert len(irs_shards) == 8
    assert (
        irs_shards[0] == "https://data.spicygov.ai/generations/irs990/yr=2019/part-000000.parquet"
    )
    # Bare host location with zero members fails closed.
    with pytest.raises(FederatedRollupError, match="bare/empty location"):
        bfr.resolve_dataset_paths(cat, "fjc-courts")

    # Test DI fetcher on load_spicygov_catalog.
    seen_urls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        seen_urls.append(url)
        if url.endswith("current.json"):
            return json.dumps(
                {
                    "release_id": "abc123",
                    "release_manifest": {
                        "remote_key": "ddk-catalogs/spicy-regs/releases/abc123/catalog/release.manifest.json"
                    },
                }
            ).encode("utf-8")
        return json.dumps(cat).encode("utf-8")

    rel_id, loaded = bfr.load_spicygov_catalog(fetcher=fake_fetch)
    assert rel_id == "abc123"
    assert loaded["id"] == "urn:spicy-regs:catalog:public"
    assert seen_urls == [
        bfr.DEFAULT_SPICYGOV_CURRENT_URL,
        "https://data.spicygov.ai/ddk-catalogs/spicy-regs/releases/abc123/catalog/catalog.ddk.json",
    ]


@pytest.mark.parametrize("forbidden", sorted(FORBIDDEN_UPSTREAM_DATASETS))
def test_planted_forbidden_datasets_including_irs990_officers_and_scdb_fail_closed(
    forbidden: str, tmp_path: Path
) -> None:
    cat = _sample_catalog()
    with pytest.raises(FederatedRollupError, match="forbidden upstream dataset"):
        bfr.resolve_dataset_paths(cat, forbidden)

    # Even direct DI injection of irs990-officers or scdb-cases into build_all_mirrors fails closed
    # without ever opening the poison path.
    poison = tmp_path / f"{forbidden}_poison.parquet"
    with pytest.raises(FederatedRollupError, match="forbidden upstream dataset"):
        bfr.build_all_mirrors(
            output_dir=tmp_path / "out",
            dataset_paths={**_make_irs_fixtures(tmp_path), forbidden: [str(poison)]},
            targets=(IRS_MIRROR_NAME,),
        )
    assert not poison.exists()


@pytest.mark.parametrize(
    "bad_col",
    [
        "payee_street1",
        "mailing_address_1",
        "email_address",
        "custodian_name",
        "contact_person_name",
        "in_care_of_name",
        "treasurer_name",
        "contributor_first_name",
        "contributor_last_name",
        "payee_first_name",
        "payee_last_name",
        "recipient_name",
        "donor_name",
        "officer_name",
        "director_name",
        "candidate_name",
        "person_name",
        "native_entry_json",
        "contact_phone",
        "voter_ssn",
        "dob",
    ],
)
def test_planted_pii_column_injection_fails_closed(bad_col: str, tmp_path: Path) -> None:
    assert find_forbidden_pii_columns(["State_Abbr", bad_col]) == [bad_col]
    with pytest.raises(FederatedRollupError, match="forbidden PII column"):
        assert_zero_pii_columns(["State_Abbr", bad_col], table_name="test_mirror")

    bad_schema = pa.schema([("id", pa.string()), (bad_col, pa.string())])
    bad_tbl = pa.table({"id": ["1"], bad_col: ["secret"]}, schema=bad_schema)
    with pytest.raises(FederatedRollupError, match="forbidden PII column"):
        bfr.write_verified_mirror(
            bad_tbl,
            table_name="poisoned_mirror",
            filename="poisoned.parquet",
            schema=bad_schema,
            primary_key=("id",),
            output_dir=tmp_path,
            inputs_read=("synthetic",),
        )
    assert not (tmp_path / "poisoned.parquet").exists()


def test_size_cap_enforcement_fails_closed_and_cleans_up(tmp_path: Path) -> None:
    schema = pa.schema([("k", pa.string()), ("v", pa.int64())])
    tbl = pa.table({"k": [f"row-{i}" for i in range(50)], "v": list(range(50))}, schema=schema)
    with pytest.raises(FederatedRollupError, match="exceeds ceiling"):
        bfr.write_verified_mirror(
            tbl,
            table_name="oversized_mirror",
            filename="oversized.parquet",
            schema=schema,
            primary_key=("k",),
            output_dir=tmp_path,
            inputs_read=("synthetic",),
            max_bytes=64,
        )
    assert not (tmp_path / "oversized.parquet").exists()


def test_end_to_end_fec_irs_fjc_mirrors_with_planted_negative_controls(tmp_path: Path) -> None:
    out_dir = tmp_path / "mirrors"
    all_paths = {
        **_make_fec_fixtures(tmp_path),
        **_make_irs_fixtures(tmp_path),
        **_make_fjc_fixtures(tmp_path),
    }
    manifest = bfr.build_all_mirrors(output_dir=out_dir, dataset_paths=all_paths)
    by_name = {a["table_name"]: a for a in manifest["artifacts"]}
    assert set(by_name) == {FEC_MIRROR_NAME, IRS_MIRROR_NAME, FJC_MIRROR_NAME}

    # Verify size cap, mirror_key format, and zero PII columns across all 3 outputs.
    for name, art in by_name.items():
        assert 0 < art["size_bytes"] <= bfr.MAX_MIRROR_PARQUET_BYTES
        assert MIRROR_KEY_RE.fullmatch(art["mirror_key"])
        pq_path = out_dir / art["filename"]
        assert_zero_pii_columns(pq.read_schema(pq_path).names, table_name=name)

    # 1. FEC assertions: no double-counting electoral_vote or combined_party_witness; sharded IE merged;
    # extreme outlier flagged; zero PII columns.
    fec_rows = pq.read_table(out_dir / bfr.FEC_MIRROR_FILENAME).to_pylist()
    fec_by_key = {
        (r["source_cycle"], r["State_Abbr"], r["office"], r["district"]): r for r in fec_rows
    }
    pa_pres = fec_by_key[(2024, "PA", "P", "00")]
    assert pa_pres["general_votes_total"] == 6_900_000
    assert pa_pres["ie_support_usd"] == 500_000.0
    assert pa_pres["ie_has_extreme_outlier_filing"] is False
    assert pa_pres["ec_allocated_disbursements_usd"] == 40_000.0
    assert pa_pres["state_active_committee_count"] == 2
    assert pa_pres["state_fec_legal_matter_count"] == 1
    assert pa_pres["state_fec_audit_finding_count"] == 1
    assert pa_pres["state_fec_fine_amount_usd"] == 15_000.0
    assert fec_by_key[(2022, "PA", "H", "07")]["general_votes_total"] == 180_000
    us_pres = fec_by_key[(2024, "US", "P", "00")]
    assert us_pres["ie_has_extreme_outlier_filing"] is True
    assert us_pres["outside_spending_profile_oppose_usd"] == 1_200_000.0
    assert fec_by_key[(2024, "PA", "H", "07")]["candidate_profile_receipts_usd"] == 900_000.0

    # 2. IRS assertions: ZERO non-election EIN rows leaked (999999999, 888888888); CTCL 2020
    # deduplicated to amended return; Democracy Fund preserved; 527 aggregated with zero PII.
    irs_rows = pq.read_table(out_dir / bfr.IRS_MIRROR_FILENAME).to_pylist()
    eins_emitted = {r["ein"] for r in irs_rows}
    assert "999999999" not in eins_emitted
    assert "888888888" not in eins_emitted
    assert {"472158694", "383926408", "123456789", "551234567"} <= eins_emitted
    irs_by_key = {(r["ein"], r["tax_year"], r["record_stream"]): r for r in irs_rows}
    ctcl_2020 = irs_by_key[("472158694", 2020, "irs990_civic")]
    assert ctcl_2020["form990_submission_year"] == 2022
    assert ctcl_2020["form990_grants_paid_usd"] == 332_090_669.0
    assert ctcl_2020["form990_schedule_i_cash_usd"] == 332_090_669.0
    pac_2024 = irs_by_key[("551234567", 2024, "irs527_political")]
    assert pac_2024["form8871_filing_count"] == 1
    assert pac_2024["irs527_contrib_usd"] == 75_000.0
    assert pac_2024["irs527_expend_usd"] == 60_000.0

    # 3. FJC assertions: 100% public-domain license, zero SCDB rows, reassigned judge keeps party,
    # senior transition + vacancy counted in 2024.
    fjc_rows = pq.read_table(out_dir / bfr.FJC_MIRROR_FILENAME).to_pylist()
    assert {r["data_license"] for r in fjc_rows} == {PUBLIC_DOMAIN_LICENSE}
    fjc_by_key = {
        (r["Year"], r["federal_circuit"], r["State_Abbr"], r["court_level"]): r for r in fjc_rows
    }
    ca_2024 = fjc_by_key[(2024, "9", "CA", "federal_district")]
    # J1 active Dem, J3 reassigned active Dem, J2 took senior status in June 2024 (before Nov 5).
    assert ca_2024["active_judge_count"] == 2
    assert ca_2024["senior_judge_count"] == 1
    assert ca_2024["total_serving_judge_count"] == 3
    assert ca_2024["active_dem_appointed_count"] == 2
    assert ca_2024["active_dem_appointed_share"] == pytest.approx(1.0)
    assert ca_2024["senior_status_transitions_in_year"] == 1
    assert ca_2024["vacancy_events_in_year"] == 1
    cir9_2024 = fjc_by_key[(2024, "9", "US", "federal_appellate")]
    assert cir9_2024["active_rep_appointed_share"] == pytest.approx(1.0)


def test_fjc_court_mapper_handles_west_virginia_dc_and_appellate() -> None:
    assert map_fjc_court(
        "U.S. District Court", "U.S. District Court for the Northern District of West Virginia"
    ) == ("federal_district", "4", "WV")
    assert map_fjc_court(
        "U.S. District Court", "U.S. District Court for the District of Columbia"
    ) == ("federal_district", "DC", "DC")
    assert map_fjc_court(
        "U.S. Court of Appeals", "U.S. Court of Appeals for the Eleventh Circuit"
    ) == ("federal_appellate", "11", "US")
    assert map_fjc_court("Supreme Court", "Supreme Court of the United States") == (
        "scotus",
        "SCOTUS",
        "US",
    )
    assert (
        map_fjc_court("U.S. Circuit Court (1801-1802)", "U.S. Circuit Court for the First Circuit")
        is None
    )


def test_open_duckdb_sets_custom_user_agent_and_resource_bounds(tmp_path: Path) -> None:
    con = bfr.open_duckdb(temp_dir=tmp_path)
    try:
        assert con.execute("SELECT current_setting('custom_user_agent')").fetchone() == (
            bfr.DEFAULT_USER_AGENT,
        )
        assert con.execute("SELECT current_setting('threads')").fetchone() == (1,)
        assert con.execute("SELECT current_setting('preserve_insertion_order')").fetchone() == (
            False,
        )
    finally:
        con.close()


def test_build_all_mirrors_rejects_unknown_or_empty_targets(tmp_path: Path) -> None:
    with pytest.raises(FederatedRollupError, match="Unknown mirror target"):
        bfr.build_all_mirrors(output_dir=tmp_path, targets=("nonexistent_mirror",))
    with pytest.raises(FederatedRollupError, match="empty targets"):
        bfr.build_all_mirrors(output_dir=tmp_path, targets=())


def test_gold_federal_voting_judges_summary_sql_isolates_scdb_and_preserves_unmatched() -> None:
    sql = (ROOT / "answers" / "tables" / "federal_voting_judges_summary.sql").read_text(
        encoding="utf-8"
    )
    assert "federal_voting_cases" not in sql
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE purcell_litigation_cases AS SELECT * FROM (VALUES
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-08-01', '2024-10-15', false, false),
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-09-01', NULL, false, false),
          ('fjc_idb_nos_441', 2024, '9', 'CA', '2024-10-01', '2024-09-01', false, false),
          ('fjc_idb_nos_441', 2024, NULL, 'FL', '2024-08-10', '2024-09-20', false, false),
          ('scdb_2026_01', 2024, '9', 'CA', NULL, '2024-06-28', true, true)
        ) t(source_feed, "Year", federal_circuit, "State_Abbr", date_filed, date_decided,
            purcell_mentioned_flag, emergency_relief_flag);

        CREATE TABLE federated_fjc_judges AS SELECT * FROM (VALUES
          (2024, '9', 'CA', 'federal_district', 40::BIGINT, 20::BIGINT, 60::BIGINT, 0.7::DOUBLE, 0.3::DOUBLE, 2::BIGINT, 3::BIGINT),
          (2024, '9', 'US', 'federal_appellate', 29::BIGINT, 18::BIGINT, 47::BIGINT, 0.55::DOUBLE, 0.45::DOUBLE, 1::BIGINT, 1::BIGINT)
        ) t("Year", federal_circuit, "State_Abbr", court_level, active_judge_count, senior_judge_count,
            total_serving_judge_count, active_dem_appointed_share, active_rep_appointed_share,
            senior_status_transitions_in_year, vacancy_events_in_year);
        """
    )
    rows = con.sql(sql).to_arrow_table().to_pylist()
    by_key = {(r["Year"], r["federal_circuit"], r["State_Abbr"]): r for r in rows}
    # CA matched both district and circuit bench; planted SCDB row MUST NOT enter counts!
    ca = by_key[(2024, "9", "CA")]
    assert ca["fjc_voting_cases_filed_count"] == 3
    assert ca["fjc_voting_cases_terminated_count"] == 1
    assert ca["purcell_fjc_case_count"] == 3
    assert ca["purcell_fjc_mentioned_count"] == 0
    assert ca["has_fjc_district_bench_row"] is True
    assert ca["district_active_judge_count"] == 40
    assert ca["circuit_active_judge_count"] == 29
    assert ca["data_license"] == PUBLIC_DOMAIN_LICENSE

    # Unmatched blank-circuit FL case stays visible with federal_circuit='UNKNOWN' and bench_row=False!
    fl = by_key[(2024, "UNKNOWN", "FL")]
    assert fl["fjc_voting_cases_filed_count"] == 1
    assert fl["fjc_voting_cases_terminated_count"] == 1
    assert fl["has_fjc_district_bench_row"] is False
    assert fl["district_active_judge_count"] is None

    # Validate SQL quality rules from answers/contracts/federal_voting_judges_summary.json.
    contract = json.loads(
        (ROOT / "answers" / "contracts" / "federal_voting_judges_summary.json").read_text(
            encoding="utf-8"
        )
    )
    con.register("out_tbl", con.sql(sql).to_arrow_table())
    for rule in contract["schema"][0]["quality"]:
        if rule["type"] == "sql":
            assert con.execute(rule["query"].replace("${object}", "out_tbl")).fetchone() == (
                rule["mustBe"],
            )


def test_odcs_contracts_match_schemas_and_pass_ddk_loader(tmp_path: Path) -> None:
    expected_sources = {
        FEC_MIRROR_NAME: FEC_SUMMARY_SCHEMA,
        IRS_MIRROR_NAME: IRS_FINANCE_SCHEMA,
        FJC_MIRROR_NAME: FJC_JUDGES_SCHEMA,
    }
    artifacts: dict[str, Any] = {}
    for name, schema in expected_sources.items():
        path = ROOT / "sources" / f"{name}.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        assert doc["apiVersion"] == "v3.2.0"
        assert doc["kind"] == "DataContract"
        props = doc["schema"][0]["properties"]
        assert [p["name"] for p in props] == schema.names
        assert_zero_pii_columns([p["name"] for p in props], table_name=name)
        cfg = doc["servers"][0]["customProperties"][0]["value"]
        assert cfg["by_hand"] is True
        assert cfg["format"] == "parquet"
        m = MIRROR_KEY_RE.fullmatch(cfg["mirror_key"])
        assert m and m.group(1) == cfg["sha256"]
        artifacts[name.replace("_", "-")] = {
            "kind": "dataset",
            "path": str(path),
            "object": name,
            "catalogId": f"urn:dad-data:dataset:{name}",
            "role": "source_record",
            "origin": "publisher",
        }

    # Verify DDK loads all 3 source contracts cleanly in a temporary project manifest.
    tmp_proj = tmp_path / "wave3b.ddk.json"
    tmp_proj.write_text(
        json.dumps(
            {
                "specVersion": "0.1",
                "kind": "project",
                "id": "urn:dad-data:wave3b-check",
                "version": "1.0.0",
                "requiredChecks": [
                    "core.documents",
                    "core.references",
                    "core.datasets",
                    "core.policies",
                ],
                "catalog": {"id": "urn:dad-data:catalog:wave3b-check"},
                "artifacts": artifacts,
            }
        ),
        encoding="utf-8",
    )
    inventory = load_project(tmp_proj, permitted_roots=[ROOT, tmp_path])
    planned = plan_tables(inventory)
    assert {t.name for t in planned} == set(expected_sources)
    src_report = check_project(tmp_proj, permitted_roots=[ROOT, tmp_path])
    assert src_report["decision"] == "passed", src_report
    assert src_report["operationalErrors"] == [], src_report

    # Verify answers contracts pass full DDK check too.
    ans_proj = tmp_path / "wave3b_answers.ddk.json"
    ans_proj.write_text(
        json.dumps(
            {
                "specVersion": "0.1",
                "kind": "project",
                "id": "urn:dad-data:wave3b-answers-check",
                "version": "1.0.0",
                "requiredChecks": [
                    "core.documents",
                    "core.references",
                    "core.datasets",
                    "core.policies",
                ],
                "catalog": {"id": "urn:dad-data:catalog:wave3b-answers-check"},
                "artifacts": {
                    "federal-voting-judges-summary": {
                        "kind": "dataset",
                        "path": str(
                            ROOT / "answers" / "contracts" / "federal_voting_judges_summary.json"
                        ),
                        "object": "federal_voting_judges_summary",
                        "catalogId": "urn:dad-data:dataset:federal_voting_judges_summary",
                        "role": "derived",
                        "origin": "rule",
                    },
                    "mart-7-equity-disability-tribal-litigation": {
                        "kind": "dataset",
                        "path": str(
                            ROOT
                            / "answers"
                            / "contracts"
                            / "mart_7_equity_disability_tribal_litigation.json"
                        ),
                        "object": "mart_7_equity_disability_tribal_litigation",
                        "catalogId": "urn:dad-data:dataset:mart_7_equity_disability_tribal_litigation",
                        "role": "derived",
                        "origin": "rule",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    ans_report = check_project(ans_proj, permitted_roots=[ROOT, tmp_path])
    assert ans_report["decision"] == "passed", ans_report
    assert ans_report["operationalErrors"] == [], ans_report

    # Verify federal_voting_judges_summary & mart_7 contracts have valid ODCS v3.2.0 schema.
    fvj = json.loads(
        (ROOT / "answers" / "contracts" / "federal_voting_judges_summary.json").read_text(
            encoding="utf-8"
        )
    )
    assert fvj["apiVersion"] == "v3.2.0"
    assert [p["name"] for p in fvj["schema"][0]["properties"] if p.get("primaryKey")] == [
        "Year",
        "federal_circuit",
        "State_Abbr",
    ]
    mart7 = json.loads(
        (
            ROOT / "answers" / "contracts" / "mart_7_equity_disability_tribal_litigation.json"
        ).read_text(encoding="utf-8")
    )
    m7_cols = {p["name"] for p in mart7["schema"][0]["properties"]}
    assert {
        "state_fjc_district_active_judges",
        "state_fjc_district_senior_judges",
        "state_fjc_district_dem_appointed_share",
        "state_fjc_district_rep_appointed_share",
        "state_fjc_district_vacancy_events",
    } <= m7_cols
    assert "state_fjc_district_*" in mart7["description"]["limitations"]


def test_mart_7_fjc_district_join_excludes_appellate_and_avoids_fanout() -> None:
    from test_answer_tables import answer_sql, one_county_of_mart_7

    con = one_county_of_mart_7()
    # Add an appellate row AND a SCOTUS row to prove mart_7 strictly joins federal_district only.
    con.execute(
        """
        INSERT INTO federated_fjc_judges VALUES
          (2024, 'CT', 'federal_appellate', 99, 99, 50, 49, 10),
          (2024, 'US', 'scotus', 9, 0, 3, 6, 0)
        """
    )
    mart7_sql = answer_sql("mart_7_equity_disability_tribal_litigation").replace(
        "make_array(", "list_value("
    )
    rows = con.execute(
        f"""
        SELECT state_fjc_district_active_judges, state_fjc_district_senior_judges,
               state_fjc_district_dem_appointed_share, state_fjc_district_rep_appointed_share,
               state_fjc_district_vacancy_events
        FROM ({mart7_sql})
        """
    ).fetchall()
    assert rows == [(8, 5, pytest.approx(0.75), pytest.approx(0.25), 1)]
