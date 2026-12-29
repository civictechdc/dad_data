"""Wave 3C Stream dd-qf60 tests: Tier-1 non-PDF federal companion contracts & regression guards.

Covers:
- ALFIN `county_finances.sql` `alfin_has_county_gov IS NULL` guard whenever ALFIN dollars are NULL.
- Verified Voting 2024 <-> EAC Voting Systems manufacturer/model normalization & linkage quality.
- Curated 2024->2026 EAVS crosswalk CSV (`sources/eac_eavs_2026_crosswalk.csv`) parity with
  `sources/survey_lists.csv`, FR 2026-00303 / 2026-07930, and OMB 3265-0006.
- Live-RefSpec-verified authority anchors CSV (`sources/federal_election_authority_anchors.csv`)
  composite key columns (`title,section`, `cfr_title,cfr_part`) and statutory attributions.
- EAC NOC/ECO JSON:API contracts: `1969` placeholder guards on dates and NOC `Year`, escaped
  apostrophe (`\\'`) and `&amp;` cleanup, `ddk check`, and real DocSpec DataFusion execution.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import shutil
import subprocess

from ddk.contract_run import plan_tables, write_job
from ddk.core import check_project, load_project
import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import read

ROOT = Path(__file__).resolve().parents[1]

TIER1_CONTRACTS = (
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
                -- 01003: county gov present in 2022, null dollars in 2024 sample
                (2022, '01003', true,  true,  400000.0, 600000.0, 1800000.0, 2500000.0),
                (2024, '01003', false, false, NULL,     NULL,     NULL,      NULL);
            """
        )
        unfiltered_sql = re.sub(
            r"\nWHERE\s+general\s*>\s*0\s+OR\s+total\s*>\s*0\s*$", "", sql_text.strip()
        )
        all_rows = {(r[0], r[1]): r[2:] for r in con.execute(unfiltered_sql).fetchall()}
        for skipped_key in ((2023, "01001"), (2024, "01003")):
            assert all_rows[skipped_key][0] is None
            assert all_rows[skipped_key][1] is None
            assert all_rows[skipped_key][3] is None
        for key, vals in all_rows.items():
            if vals[0] is None and vals[1] is None:
                assert vals[3] is None, f"row {key} leaked non-NULL alfin_has_county_gov={vals[3]}"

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

    for bad_maker in ("Not Applicable", "N/A", "Unknown Vendor", "Hand Counted Paper", "", None):
        assert normalize_voting_vendor(bad_maker) is None


# ---------------------------------------------------------------------------
# 3. Curated 2026 EAVS crosswalk & RefSpec federal authority anchor CSVs
# ---------------------------------------------------------------------------


def test_curated_2026_eavs_crosswalk_and_federal_authority_anchors_csvs() -> None:
    cw_path = ROOT / "sources" / "eac_eavs_2026_crosswalk.csv"
    with cw_path.open(encoding="utf-8") as fh:
        cw_rows = list(csv.DictReader(fh))
    pks = [r["timeseries_column"] for r in cw_rows]
    assert len(pks) == len(set(pks)) == 12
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

    an_path = ROOT / "sources" / "federal_election_authority_anchors.csv"
    with an_path.open(encoding="utf-8") as fh:
        an_rows = list(csv.DictReader(fh))
    anchor_ids = [r["anchor_id"] for r in an_rows]
    assert len(anchor_ids) == len(set(anchor_ids)) == 31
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
        "law:89-110",
        "law:109-246",
        "law:117-328",
        "usc:52-20901",
        "usc:52-20971",
        "usc:52-21081",
        "usc:52-20501",
        "usc:52-10101",
        "usc:3-1",
    }
    assert required_ids <= set(by_id)
    assert by_id["component:CISA"]["refspec_iri"] == "urn:ref:federal-hierarchy-org:500044551"

    # P1-2 regression: real RefSpec composite key column names + native title/section columns
    for row in an_rows:
        if row["anchor_kind"] == "usc_section":
            assert row["refspec_key_column"] == "title,section"
            assert row["refspec_title_num"].isdigit()
            assert row["refspec_section_or_part"]
        elif row["anchor_kind"] == "cfr_part":
            assert row["refspec_key_column"] == "cfr_title,cfr_part"
            assert row["refspec_title_num"].isdigit()
            assert row["refspec_section_or_part"]
    # Statutory attribution fixes verified
    assert by_id["usc:52-10101"]["related_statute_key"] == "89-110"
    assert "HAVA Sec. 301 Voting Systems Standards" in by_id["usc:52-21081"]["official_title"]
    assert "HAVA Sec. 231" in by_id["usc:52-20971"]["official_title"]


# ---------------------------------------------------------------------------
# 4. Tier-1 ODCS v3.2.0 contracts: ddk check + real DocSpec DataFusion run
# ---------------------------------------------------------------------------


def test_tier1_odcs_contracts_ddk_check_and_docspec_execution(tmp_path: Path) -> None:
    """Verify all 4 Tier-1 companion contracts pass ddk check and execute in DocSpec."""
    home_leak_re = re.compile(r"(/" + r"Users/|/" + r"home/|" + chr(126) + r"/)")
    email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

    (tmp_path / "sources").mkdir()
    for stem in TIER1_CONTRACTS:
        src = ROOT / "sources" / f"{stem}.json"
        raw_text = src.read_text(encoding="utf-8")
        assert not home_leak_re.search(raw_text)
        assert not email_re.search(raw_text)
        doc = json.loads(raw_text)
        assert doc["apiVersion"] == "v3.2.0"
        assert doc["id"] == f"urn:dad-data:contract:{stem}"
        pks = [p for p in doc["schema"][0]["properties"] if p.get("primaryKey")]
        assert pks
        shutil.copy2(src, tmp_path / "sources" / f"{stem}.json")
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
        for stem in TIER1_CONTRACTS
    }
    proj_path = tmp_path / "project.ddk.json"
    proj_path.write_text(json.dumps(proj), encoding="utf-8")

    report = check_project(proj_path)
    assert report["decision"] == "passed", [c for c in report["checks"] if c["status"] != "passed"]
    inventory = load_project(proj_path)
    tables = plan_tables(inventory)
    assert {t.name for t in tables} == set(TIER1_CONTRACTS)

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
                    # Row 0 plants a 1969 placeholder in field_date_noc so Year must fall back
                    # to field_year_noc (2007), while noc_date becomes NULL.
                    "field_date_noc": "1969-12-31" if i == 0 else "2007-07-17",
                    "field_year_noc": "2007-01-01",
                    "field_noc_topic": {
                        "value": 'ES&amp;S "Quoted" Manufacturer\'s Rule'
                        if i == 0
                        else f"Topic {i}",
                        "format": "basic_html_new",
                        "processed": "<p>Topic</p>\n",
                    },
                    "field_description": {
                        "value": "Applies to ES&amp;S and manufacturer's filings.",
                        "format": "plain_text",
                        "processed": "<p>Applies</p>\n",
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
                    "field_manufacturer": "Election Systems & Software, Inc (ES&S)",
                    "field_testing_lab": "Pro V&V",
                    "field_date_submitted_by_manufact": "0023-07-17" if i == 0 else "2020-01-10",
                    "field_date_approved_by_vstl": "1969-12-31" if i == 0 else "2020-04-08",
                    "field_date_approved_by_eac": "2020-04-13",
                    "field_eac_approver": "Jerome Lovato",
                    "field_impacted_device_system": {
                        "value": 'ES&amp;S "EVS" Manufacturer\'s Scanner' if i == 0 else "EVS 6.3",
                        "format": "plain_text",
                        "processed": "<p>EVS</p>\n",
                    },
                    "field_short_description_of_chang": {
                        "value": 'Updated ES&amp;S "COTS" driver\'s firmware.'
                        if i == 0
                        else "Fix.",
                        "format": "plain_text",
                        "processed": "<p>Fix</p>\n",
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

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    job, _ = write_job(
        inventory,
        tables,
        {
            "eac_eavs_2026_crosswalk": [_write_raw("cw", cw_raw)],
            "federal_election_authority_anchors": [_write_raw("an", an_raw)],
            "eac_notices_of_clarification": [_write_raw("noc", noc_raw)],
            "eac_engineering_change_orders": [_write_raw("eco", eco_raw)],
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
    assert pq.read_table(outputs["eac_eavs_2026_crosswalk"]).num_rows == 12
    anchors_out = pq.read_table(outputs["federal_election_authority_anchors"]).to_pylist()
    assert len(anchors_out) == 31
    hava301 = next(r for r in anchors_out if r["anchor_id"] == "usc:52-21081")
    assert (hava301["refspec_title_num"], hava301["refspec_section_or_part"]) == (52, "21081")

    noc_out = pq.read_table(outputs["eac_notices_of_clarification"]).to_pylist()
    assert len(noc_out) == 21
    assert noc_out[0]["Year"] == 2007
    assert noc_out[0]["noc_date"] is None
    assert noc_out[0]["noc_topic"] == 'ES&S "Quoted" Manufacturer\'s Rule'
    assert noc_out[0]["noc_summary"] == "Applies to ES&S and manufacturer's filings."
    assert noc_out[0]["eac_url"] == "https://www.eac.gov/noc-07-01"

    eco_out = pq.read_table(outputs["eac_engineering_change_orders"]).to_pylist()
    assert len(eco_out) == 205
    assert eco_out[0]["submitted_date"] == "0023-07-17"
    assert eco_out[0]["vstl_approved_date"] is None
    assert eco_out[0]["impacted_system"] == 'ES&S "EVS" Manufacturer\'s Scanner'
    assert eco_out[0]["change_summary"] == 'Updated ES&S "COTS" driver\'s firmware.'
