"""Planted tests for serc3dd-7x9s: LegiScan GAITS Pro 2007-2027 Gold mirrors & state legislation."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import answers
from read import MIRROR_KEY_RE, refuse_private

ROOT = Path(__file__).resolve().parents[1]
TOOLS_R2_ROOT = ROOT / "tools" / "r2_silver_intake"
if str(TOOLS_R2_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOLS_R2_ROOT))

from r2_silver_intake.cli.build_legiscan_gold import (
    BILLS_SUMMARY_FILENAME,
    BILLS_SUMMARY_SCHEMA,
    CROSSWALK_FILENAME,
    CROSSWALK_SCHEMA,
    FORBIDDEN_LEGISCAN_COLUMNS,
    MAX_MIRROR_PARQUET_BYTES,
    ROLLCALLS_FILENAME,
    ROLLCALLS_SCHEMA,
    TEXTS_INDEX_FILENAME,
    TEXTS_INDEX_SCHEMA,
    _build_bills_and_rollcalls_from_yearly,
    _validate_gold_parquet,
    build_legiscan_gold,
    classify_election_bill,
)


def _duck_sql(name: str) -> str:
    sql = answers.expand((ROOT / "answers" / "tables" / f"{name}.sql").read_text(encoding="utf-8"))
    sql = re.sub(r"(\w+_value\(\w+)\) IGNORE NULLS", r"\1 IGNORE NULLS)", sql)
    return sql.replace("LEFT ANTI JOIN", "ANTI JOIN").replace("* EXCEPT", "* EXCLUDE")


def _build_synthetic_legiscan_inputs(root: Path) -> dict[str, Path]:
    """Create minimal synthetic LegiScan Parquets including federal state_id=52, PII traps & HTML."""
    raw = root / "inputs"
    raw.mkdir(parents=True, exist_ok=True)

    # 1. Crosswalk with bio_json + name-part columns + state_id=52 ('US') federal member.
    crosswalk_pq = raw / "legiscan_people_crosswalk.parquet"
    pq.write_table(
        pa.table(
            {
                "people_id": pa.array([101, 102], type=pa.int64()),
                "person_hash": ["hash_ca", "hash_us"],
                "bioguide_id": [None, "S000148"],
                "opensecrets_id": [None, "N00001093"],
                "votesmart_id": pa.array([12345, 26976], type=pa.int64()),
                "ftm_eid": pa.array([9991, 9992], type=pa.int64()),
                "knowwho_pid": pa.array([5001, 5002], type=pa.int64()),
                "ballotpedia": ["Jane_State", "Chuck_Schumer"],
                "state_id": pa.array([5, 52], type=pa.int32()),
                "state_abbr": ["CA", "US"],
                "party_id": pa.array([1, 1], type=pa.int32()),
                "party": ["D", "D"],
                "role_id": pa.array([1, 2], type=pa.int32()),
                "role": ["Rep", "Sen"],
                "legislator_name": ["Jane State", "Chuck Schumer"],
                "legislator_first_name": ["Jane", "Chuck"],
                "legislator_middle_name": [None, None],
                "legislator_last_name": ["State", "Schumer"],
                "suffix": [None, None],
                "nickname": [None, None],
                "district": ["HD-001", "SD-NY"],
                "state_federal": pa.array([0, 1], type=pa.int32()),
                "committee_sponsor": pa.array([0, 0], type=pa.int32()),
                "committee_id": pa.array([0, 0], type=pa.int32()),
                "bio_json": ['{"personal": "drop_me"}', '{"personal": "drop_me_too"}'],
                "first_seen_year": pa.array([2023, 2007], type=pa.int32()),
                "last_seen_year": pa.array([2026, 2026], type=pa.int32()),
                "sessions_seen_count": pa.array([2, 10], type=pa.int32()),
                "parties_seen": ["D", "D"],
                "roles_seen": ["Rep", "Sen"],
                "districts_seen": ["HD-001", "SD-NY"],
            }
        ),
        crosswalk_pq,
    )

    # 2. 2025-2026 bill texts index with both PDF and non-PDF HTML docs + federal US bill.
    texts_pq = raw / "election_bill_texts_2025_2026_index.parquet"
    pq.write_table(
        pa.table(
            {
                "ok": [True, True, True],
                "doc_id": pa.array([3001, 3002, 3003], type=pa.int64()),
                "bill_id": pa.array([1001, 1002, 1003], type=pa.int64()),
                "session_id": pa.array([2101, 2101, 2199], type=pa.int64()),
                "state_abbr": ["CA", "CA", "US"],
                "year_start": pa.array([2025, 2025, 2025], type=pa.int64()),
                "bill_number": ["AB10", "AB11", "HR1"],
                "enacted": pa.array([1, 0, 0], type=pa.int64()),
                "status": pa.array([4, 1, 1], type=pa.int64()),
                "text_type": ["Chaptered", "Introduced", "Introduced"],
                "text_date": ["2025-10-01", "2025-02-01", "2025-01-10"],
                "mime": ["text/html", "application/pdf", "text/html"],
                "mime_id": pa.array([1, 2, 1], type=pa.int64()),
                "decoded_bytes": pa.array([12345, 54321, 9876], type=pa.int64()),
                "md5": ["a" * 32, "b" * 32, "c" * 32],
                "md5_matches_api": [True, True, True],
                "sha256": ["1" * 64, "2" * 64, "3" * 64],
                "rel_path": [
                    "CA/2025/AB10_bill1001_doc3001.html",
                    "CA/2025/AB11_bill1002_doc3002.pdf",
                    "US/2025/HR1_bill1003_doc3003.html",
                ],
                "downloaded_at_utc": ["2026-12-18T00:00:00Z"] * 3,
            }
        ),
        texts_pq,
    )

    # 3. Yearly raw tables (2025) including a false-positive tax election bill & state_id=52 US bill.
    yr_root = raw / "parquet_by_year"
    for sub in ("bills", "bill_subjects", "bill_sponsors", "rollcalls", "bill_texts"):
        (yr_root / sub).mkdir(parents=True, exist_ok=True)

    pq.write_table(
        pa.table(
            {
                "bill_id": pa.array([1001, 1002, 1003, 1004], type=pa.int64()),
                "session_id": pa.array([2101, 2101, 2199, 2101], type=pa.int32()),
                "state_id": pa.array([5, 5, 52, 5], type=pa.int32()),
                "state_abbr": ["CA", "CA", "US", "CA"],
                "year_start": pa.array([2025, 2025, 2025, 2025], type=pa.int32()),
                "year_end": pa.array([2026, 2026, 2026, 2026], type=pa.int32()),
                "congress": pa.array([None, None, 119, None], type=pa.int32()),
                "congress_bill_id": [None, None, "119-hr-1", None],
                "bill_number": ["AB10", "AB11", "HR1", "AB99"],
                "title": [
                    "Absentee ballot drop box security",
                    "Voter registration modernization",
                    "Federal Voting Rights Act enforcement",
                    "Pass-through entity tax election",  # false positive -> excluded
                ],
                "description": [
                    "Sets mail-in ballot drop box rules",
                    "Updates online voter registration",
                    "Protects voting rights in federal elections",
                    "Corporate tax election filing rule",
                ],
                "status": pa.array([4, 1, 1, 4], type=pa.int32()),
            }
        ),
        yr_root / "bills" / "2025.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "bill_id": pa.array([1001, 1002, 1003, 1004], type=pa.int64()),
                "subject_name": ["Elections", "Voters", "Voting Rights", "Taxation"],
            }
        ),
        yr_root / "bill_subjects" / "2025.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "bill_id": pa.array([1001, 1002, 1003], type=pa.int64()),
                "people_id": pa.array([101, 101, 102], type=pa.int64()),
                "party": ["D", "D", "D"],
                "sponsor_type_id": pa.array([1, 1, 1], type=pa.int32()),
                "sponsor_order": pa.array([1, 1, 1], type=pa.int32()),
            }
        ),
        yr_root / "bill_sponsors" / "2025.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "bill_id": pa.array([1001, 1002, 1003], type=pa.int64()),
                "doc_id": pa.array([3001, 3002, 3003], type=pa.int64()),
                "date": ["2025-10-01", "2025-02-01", "2025-01-10"],
                "type_id": pa.array([6, 1, 1], type=pa.int32()),
                "mime": ["text/html", "application/pdf", "text/html"],
            }
        ),
        yr_root / "bill_texts" / "2025.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "roll_call_id": pa.array([9001, 9002], type=pa.int64()),
                "bill_id": pa.array([1001, 1003], type=pa.int64()),
                "session_id": pa.array([2101, 2199], type=pa.int32()),
                "date": ["2025-09-15", "2025-03-01"],
                "desc": ["Final Passage", "House Passage"],
                "yea": pa.array([60, 220], type=pa.int32()),
                "nay": pa.array([18, 210], type=pa.int32()),
                "nv": pa.array([1, 2], type=pa.int32()),
                "absent": pa.array([1, 3], type=pa.int32()),
                "total": pa.array([80, 435], type=pa.int32()),
                "passed": pa.array([1, 1], type=pa.int32()),
                "chamber": ["Assembly", "House"],
                "chamber_id": pa.array([19, 114], type=pa.int32()),
            }
        ),
        yr_root / "rollcalls" / "2025.parquet",
    )
    return {
        "crosswalk": crosswalk_pq,
        "texts": texts_pq,
        "yr_root": yr_root,
    }


def test_a_bill_that_only_mentions_an_election_is_no_election_bill() -> None:
    """Titles as printed in Georgia Laws 2025, volume 2 (acts 55, 161 and 204)."""
    tax_break = (
        "To provide for a new homestead exemption from City of Brunswick ad valorem taxes for municipal purposes "
        "in a designated percentage off such assessed value based upon length of ownership of such homestead; "
        "to provide for a referendum, effective dates, automatic repeal, mandatory execution of election, and "
        "judicial remedies regarding failure to comply; to provide for related matters"
    )
    board = (
        "To amend an Act creating a board of elections and registration for Dawson County, approved April 23, "
        "1998 (Ga. L. 1998, p. 4680), as amended, to provide for staggered terms of the board"
    )
    judge = (
        "To provide that future elections for the office of probate judge of Baker County shall be "
        "nonpartisan elections"
    )
    assert classify_election_bill("Brunswick, City of; homestead exemption", tax_break, []) is None
    assert (
        classify_election_bill(
            "Brunswick, City of; homestead exemption",
            tax_break.replace("mandatory execution of election", "MANDATORY EXECUTION OF ELECTION"),
            [],
        )
        is None
    )
    assert (
        classify_election_bill(
            "Brunswick, City of; homestead exemption",
            tax_break.replace(
                "mandatory execution of election", "Mandatory Execution of an Election"
            ),
            [],
        )
        is None
    )
    assert (
        classify_election_bill(
            "Homestead exemption",
            "Provides a local governing authority an election to opt out of the statewide base-year assessment",
            [],
        )
        is None
    )
    assert (
        classify_election_bill(
            "Municipal utility fund",
            "Grants each municipality an Election to Opt In to the regional infrastructure pool",
            [],
        )
        is None
    )
    assert (
        classify_election_bill(
            "Brunswick, City of; homestead exemption", tax_break + "; absentee ballot", []
        )
        == "absentee_mail_ballot"
    )
    assert (
        classify_election_bill(
            "Brunswick, City of; homestead exemption", tax_break + "; absentee ballots", []
        )
        == "elections_voting_core"
    )
    assert classify_election_bill("", board, []) == "elections_voting_core"
    assert classify_election_bill("", judge, []) == "elections_voting_core"


def test_legiscan_federal_guard_pii_stripping_and_html_flag(tmp_path: Path) -> None:
    """Verify state_id=52/'US' federal guard, bio_json/PII stripping, and non-PDF HTML flag."""
    # False-positive tax election bill must be excluded by classifier.
    assert classify_election_bill("Pass-through entity tax election", "Tax filing", []) is None
    assert classify_election_bill("Absentee ballot drop box", "", []) == "absentee_mail_ballot"

    inputs = _build_synthetic_legiscan_inputs(tmp_path)
    yearly_dirs = {
        sub: {2025: inputs["yr_root"] / sub / "2025.parquet"}
        for sub in ("bills", "bill_subjects", "bill_sponsors", "rollcalls", "bill_texts")
    }
    out_dir = tmp_path / "gold"
    report = build_legiscan_gold(
        output_dir=out_dir,
        crosswalk_parquet=inputs["crosswalk"],
        bill_texts_index_parquet=inputs["texts"],
        yearly_dirs=yearly_dirs,
    )
    assert report["election_bills_total"] == 3  # AB99 excluded!
    assert report["election_bills_enacted"] == 1
    assert report["election_rollcalls_total"] == 2
    assert report["legislators_total"] == 2
    assert report["bill_texts_2025_2026_total"] == 3
    assert report["bill_texts_2025_2026_non_pdf_html"] == 2

    # 1. Federal guard holds across ALL 4 outputs: ZERO 'US' in State_Abbr!
    for fname in (
        BILLS_SUMMARY_FILENAME,
        ROLLCALLS_FILENAME,
        CROSSWALK_FILENAME,
        TEXTS_INDEX_FILENAME,
    ):
        tbl = pq.read_table(out_dir / fname)
        refuse_private(tbl.schema.names, fname)
        assert not (set(tbl.schema.names) & FORBIDDEN_LEGISCAN_COLUMNS)
        rows = tbl.to_pylist()
        assert all(r["State_Abbr"] != "US" for r in rows), f"'US' leaked into State_Abbr in {fname}"
        fed_rows = [r for r in rows if r["is_federal_congress"]]
        state_rows = [r for r in rows if not r["is_federal_congress"]]
        assert len(fed_rows) >= 1 and len(state_rows) >= 1
        assert all(r["State_Abbr"] is None and r["jurisdiction_code"] == "US" for r in fed_rows)
        assert all(
            r["State_Abbr"] == r["jurisdiction_code"] and r["State_Abbr"] != "US"
            for r in state_rows
        )

    # 2. Crosswalk dropped bio_json & name-part columns while preserving external legislator IDs.
    cw_tbl = pq.read_table(out_dir / CROSSWALK_FILENAME)
    assert "bio_json" not in cw_tbl.schema.names
    assert "legislator_first_name" not in cw_tbl.schema.names
    assert "legislator_last_name" not in cw_tbl.schema.names
    for ext_id in (
        "bioguide_id",
        "opensecrets_id",
        "votesmart_id",
        "ftm_eid",
        "knowwho_pid",
        "ballotpedia",
    ):
        assert ext_id in cw_tbl.schema.names
    fed_leg = next(r for r in cw_tbl.to_pylist() if r["people_id"] == 102)
    assert fed_leg["bioguide_id"] == "S000148"
    assert fed_leg["State_Abbr"] is None and fed_leg["jurisdiction_code"] == "US"

    # 3. Non-PDF HTML flag distinguishes .html vs .pdf accurately.
    tx_rows = {r["doc_id"]: r for r in pq.read_table(out_dir / TEXTS_INDEX_FILENAME).to_pylist()}
    assert tx_rows[3001]["is_non_pdf_html"] is True
    assert tx_rows[3002]["is_non_pdf_html"] is False
    assert tx_rows[3003]["is_non_pdf_html"] is True

    # 4. Execute answers/tables/state_election_legislation.sql + contract quality rules in DuckDB.
    con = duckdb.connect(config={"threads": 1})
    con.execute(
        f"CREATE TABLE legiscan_election_bills_summary AS SELECT * FROM read_parquet('{out_dir / BILLS_SUMMARY_FILENAME}')"
    )
    con.execute(
        f"CREATE TABLE legiscan_election_rollcalls AS SELECT * FROM read_parquet('{out_dir / ROLLCALLS_FILENAME}')"
    )
    con.execute(
        f"CREATE TABLE legiscan_bill_texts_2025_2026_index AS SELECT * FROM read_parquet('{out_dir / TEXTS_INDEX_FILENAME}')"
    )
    con.execute("""
        CREATE TABLE ncsl_bills (
            "Year" BIGINT, "State_Abbr" VARCHAR, ncsl_bill_count DOUBLE, ncsl_enacted_count DOUBLE
        );
        INSERT INTO ncsl_bills VALUES
            (2025, 'CA', 5.0, 2.0),
            (2005, 'CA', 3.0, 1.0);
    """)
    con.execute(
        f"CREATE TABLE state_election_legislation AS {_duck_sql('state_election_legislation')}"
    )
    ans = {
        (r[0], r[1]): r[2:]
        for r in con.execute(
            """
            SELECT "Year", jurisdiction_code, "State_Abbr", is_federal_congress,
                   legiscan_bill_count, legiscan_enacted_count, legiscan_rollcall_count,
                   legiscan_bill_text_doc_count, legiscan_bill_text_html_doc_count,
                   ncsl_bill_count, ncsl_enacted_count,
                   legiscan_vs_ncsl_bill_diff, source_coverage
            FROM state_election_legislation
            """
        ).fetchall()
    }
    # Both series matched for (2025, CA)
    assert ans[(2025, "CA")] == ("CA", False, 2, 1, 1, 2, 1, 5, 2, -3, "both")
    # Federal Congress preserved with State_Abbr=NULL, ncsl=NULL (never dropped or zero-filled!)
    assert ans[(2025, "US")] == (None, True, 1, 0, 1, 1, 1, None, None, None, "legiscan_only")
    # Pre-2007 NCSL-only row preserved with legiscan=NULL!
    assert ans[(2005, "CA")] == ("CA", False, None, None, None, None, None, 3, 1, None, "ncsl_only")

    contract = json.loads(
        (ROOT / "answers" / "contracts" / "state_election_legislation.json").read_text(
            encoding="utf-8"
        )
    )
    for rule in contract["schema"][0]["quality"]:
        if rule["type"] == "sql":
            q = rule["query"].replace("${object}", "state_election_legislation")
            assert con.execute(q).fetchone()[0] == rule["mustBe"], f"Rule failed: {rule['id']}"
    con.close()


def test_negative_controls_us_in_state_abbr_and_bio_json_fail_closed(tmp_path: Path) -> None:
    """Tampered Parquets putting 'US' in State_Abbr or leaking bio_json MUST fail validation."""
    bad_us = tmp_path / "bad_us.parquet"
    pq.write_table(
        pa.table(
            {
                "Year": pa.array([2025], type=pa.int64()),
                "jurisdiction_code": ["US"],
                "State_Abbr": ["US"],  # VIOLATION!
                "is_federal_congress": [True],
                "session_id": pa.array([2199], type=pa.int64()),
                "primary_sponsor_party": ["D"],
                "election_match_category": ["elections_voting_core"],
                "bill_count": pa.array([1], type=pa.int64()),
                "enacted_count": pa.array([0], type=pa.int64()),
                "rollcall_bill_count": pa.array([0], type=pa.int64()),
                "html_text_count": pa.array([0], type=pa.int64()),
            },
            schema=BILLS_SUMMARY_SCHEMA,
        ),
        bad_us,
    )
    with pytest.raises(ValueError, match="federal guard"):
        _validate_gold_parquet(
            bad_us,
            (
                "Year",
                "jurisdiction_code",
                "session_id",
                "primary_sponsor_party",
                "election_match_category",
            ),
            expected_schema=BILLS_SUMMARY_SCHEMA,
            temp_directory=tmp_path,
            memory_limit="512MB",
        )

    bad_bio = tmp_path / "bad_bio.parquet"
    pq.write_table(
        pa.table({"people_id": pa.array([1], type=pa.int64()), "bio_json": ['{"secret": 1}']}),
        bad_bio,
    )
    with pytest.raises(ValueError, match="forbidden columns"):
        _validate_gold_parquet(
            bad_bio,
            ("people_id",),
            expected_schema=CROSSWALK_SCHEMA,
            temp_directory=tmp_path,
            memory_limit="512MB",
        )

    # P2-1: NULL is_federal_congress must fail closed in validator (never slip through 3-valued SQL).
    bad_null_fed = tmp_path / "bad_null_fed.parquet"
    pq.write_table(
        pa.table(
            {
                "Year": pa.array([2025], type=pa.int64()),
                "jurisdiction_code": ["CA"],
                "State_Abbr": ["CA"],
                "is_federal_congress": pa.array([None], type=pa.bool_()),
                "session_id": pa.array([2101], type=pa.int64()),
                "primary_sponsor_party": ["D"],
                "election_match_category": ["elections_voting_core"],
                "bill_count": pa.array([1], type=pa.int64()),
                "enacted_count": pa.array([0], type=pa.int64()),
                "rollcall_bill_count": pa.array([0], type=pa.int64()),
                "html_text_count": pa.array([0], type=pa.int64()),
            },
            schema=BILLS_SUMMARY_SCHEMA,
        ),
        bad_null_fed,
    )
    with pytest.raises(ValueError, match="federal guard"):
        _validate_gold_parquet(
            bad_null_fed,
            (
                "Year",
                "jurisdiction_code",
                "session_id",
                "primary_sponsor_party",
                "election_match_category",
            ),
            expected_schema=BILLS_SUMMARY_SCHEMA,
            temp_directory=tmp_path,
            memory_limit="512MB",
        )


def test_null_state_id_federal_guard_and_zero_match_empty_table(tmp_path: Path) -> None:
    """P2-1 & P2-2: state_id=None yields non-null False (not NULL); 0-match yields empty schema."""
    inputs = _build_synthetic_legiscan_inputs(tmp_path)
    # Plant state_id=None on a state='CA' legislator and bill so 3-valued SQL cannot emit NULL.
    cw_orig = pq.read_table(inputs["crosswalk"]).to_pydict()
    cw_orig["state_id"][0] = None
    cw_null_pq = tmp_path / "crosswalk_null_state_id.parquet"
    pq.write_table(pa.table(cw_orig, schema=pq.read_schema(inputs["crosswalk"])), cw_null_pq)

    bills_path = inputs["yr_root"] / "bills" / "2025.parquet"
    b_orig = pq.read_table(bills_path).to_pydict()
    b_orig["state_id"][0] = None  # CA bill with NULL state_id
    pq.write_table(pa.table(b_orig, schema=pq.read_schema(bills_path)), bills_path)

    yearly_dirs = {
        sub: {2025: inputs["yr_root"] / sub / "2025.parquet"}
        for sub in ("bills", "bill_subjects", "bill_sponsors", "rollcalls", "bill_texts")
    }
    out_dir = tmp_path / "gold_null_state_id"
    build_legiscan_gold(
        output_dir=out_dir,
        crosswalk_parquet=cw_null_pq,
        bill_texts_index_parquet=inputs["texts"],
        yearly_dirs=yearly_dirs,
    )
    for fname in (BILLS_SUMMARY_FILENAME, ROLLCALLS_FILENAME, CROSSWALK_FILENAME):
        rows = pq.read_table(out_dir / fname).to_pylist()
        ca_rows = [r for r in rows if r["jurisdiction_code"] == "CA"]
        assert ca_rows and all(
            r["is_federal_congress"] is False and r["State_Abbr"] == "CA" for r in ca_rows
        )

    # P2-2: Zero election-bill match returns cleanly typed empty summary/rollcalls tables.
    empty_bills = tmp_path / "only_tax_bills.parquet"
    pq.write_table(
        pa.table(
            {
                "bill_id": pa.array([9999], type=pa.int64()),
                "session_id": pa.array([2101], type=pa.int32()),
                "state_id": pa.array([5], type=pa.int32()),
                "state_abbr": ["CA"],
                "year_start": pa.array([2025], type=pa.int32()),
                "year_end": pa.array([2026], type=pa.int32()),
                "congress": pa.array([None], type=pa.int32()),
                "congress_bill_id": [None],
                "bill_number": ["AB99"],
                "title": ["Pass-through entity tax election"],
                "description": ["Corporate tax election filing rule"],
                "status": pa.array([4], type=pa.int32()),
            }
        ),
        empty_bills,
    )
    con = duckdb.connect(":memory:")
    try:
        empty_sum, empty_rc = _build_bills_and_rollcalls_from_yearly(
            con=con,
            yearly_dirs={"bills": {2025: empty_bills}},
            crosswalk_path=cw_null_pq,
            work_dir=tmp_path,
        )
    finally:
        con.close()
    assert empty_sum.num_rows == 0 and empty_sum.schema.names == BILLS_SUMMARY_SCHEMA.names
    assert empty_rc.num_rows == 0 and empty_rc.schema.names == ROLLCALLS_SCHEMA.names


def test_legiscan_odcs_contracts_and_built_mirrors_integrity() -> None:
    """Validate all 4 LegiScan ODCS source contracts, CC BY 4.0 wording, PKs, and built mirrors."""
    specs = [
        (
            "legiscan_election_bills_summary",
            BILLS_SUMMARY_SCHEMA,
            [
                "Year",
                "jurisdiction_code",
                "session_id",
                "primary_sponsor_party",
                "election_match_category",
            ],
        ),
        ("legiscan_election_rollcalls", ROLLCALLS_SCHEMA, ["roll_call_id"]),
        ("legiscan_legislator_crosswalk", CROSSWALK_SCHEMA, ["people_id"]),
        ("legiscan_bill_texts_2025_2026_index", TEXTS_INDEX_SCHEMA, ["doc_id"]),
    ]
    for name, expected_schema, expected_pks in specs:
        path = ROOT / "sources" / f"{name}.json"
        contract = json.loads(path.read_text(encoding="utf-8"))
        assert contract["apiVersion"] == "v3.2.0"
        assert "CC BY 4.0" in json.dumps(contract["description"])
        read_cfg = next(
            p["value"]
            for p in contract["servers"][0]["customProperties"]
            if p["vendor"] == "ddk" and p["property"] == "read"
        )
        assert read_cfg["by_hand"] is True
        assert read_cfg["format"] == "parquet"
        m = MIRROR_KEY_RE.fullmatch(read_cfg["mirror_key"])
        assert m is not None and m.group(1) == read_cfg["sha256"]

        props = contract["schema"][0]["properties"]
        assert [p["name"] for p in props] == expected_schema.names
        refuse_private([p["name"] for p in props], str(path))
        assert not (set(expected_schema.names) & FORBIDDEN_LEGISCAN_COLUMNS)
        pks = [
            p["name"]
            for p in sorted(
                (p for p in props if p.get("primaryKey")),
                key=lambda p: p["primaryKeyPosition"],
            )
        ]
        assert pks == expected_pks

    # Verify built live mirrors in $HOME/.cache/dad-data-wave2c/ when present.
    cache_dir = Path.home() / ".cache" / "dad-data-wave2c"
    if (cache_dir / BILLS_SUMMARY_FILENAME).is_file():
        for fname in (
            BILLS_SUMMARY_FILENAME,
            ROLLCALLS_FILENAME,
            CROSSWALK_FILENAME,
            TEXTS_INDEX_FILENAME,
        ):
            p = cache_dir / fname
            assert p.is_file() and p.stat().st_size <= MAX_MIRROR_PARQUET_BYTES
        con = duckdb.connect(config={"threads": 1})
        bills_tot, enacted_tot, us_bills = con.execute(
            f"""
            SELECT sum(bill_count), sum(enacted_count),
                   count(*) FILTER (WHERE upper(coalesce("State_Abbr", '')) = 'US')
            FROM read_parquet('{cache_dir / BILLS_SUMMARY_FILENAME}')
            """
        ).fetchone()
        rc_tot, us_rc = con.execute(
            f"""
            SELECT count(*), count(*) FILTER (WHERE upper(coalesce("State_Abbr", '')) = 'US')
            FROM read_parquet('{cache_dir / ROLLCALLS_FILENAME}')
            """
        ).fetchone()
        cw_tot, us_cw = con.execute(
            f"""
            SELECT count(*), count(*) FILTER (WHERE upper(coalesce("State_Abbr", '')) = 'US')
            FROM read_parquet('{cache_dir / CROSSWALK_FILENAME}')
            """
        ).fetchone()
        tx_tot, html_tot, us_tx = con.execute(
            f"""
            SELECT count(*), count(*) FILTER (WHERE is_non_pdf_html),
                   count(*) FILTER (WHERE upper(coalesce("State_Abbr", '')) = 'US')
            FROM read_parquet('{cache_dir / TEXTS_INDEX_FILENAME}')
            """
        ).fetchone()
        con.close()
        assert (bills_tot, enacted_tot, us_bills) == (71053, 12221, 0)
        assert (rc_tot, us_rc) == (65955, 0)
        assert (cw_tot, us_cw) == (22830, 0)
        assert (tx_tot, html_tot, us_tx) == (3621, 1419, 0)
