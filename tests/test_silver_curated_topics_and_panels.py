"""Planted negative controls for Wave 2B curated Silver contracts & Wave 1C k>=11 panel wiring."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil

from ddk.core import check_project
import duckdb
import pyarrow.parquet as pq
import pytest

from read import MIRROR_KEY_RE

HERE = Path(__file__).resolve().parents[1]
WAVE2B_CACHE = Path.home() / ".cache" / "dad-data-wave2b"
PANEL_K11_CACHE = Path.home() / ".cache" / "dad-data-panel-k11"

CURATED_TOPIC_SOURCES: tuple[str, ...] = (
    "silver_ces_state_year",
    "silver_ga_rla_audit_summary",
    "silver_fl_evid_hourly_checkins",
    "silver_geojson_precinct_coverage",
    "silver_openelections_county_summary",
    "silver_tx_2024_vtd_county_summary",
    "silver_state_precinct_turnout_excel",
)

PANEL_K11_SOURCES: tuple[str, ...] = (
    "nv_washoe_mail_k11_rollup",
    "nv_washoe_mail_cure_k11_rollup",
    "nv_washoe_mail_transit_k11_rollup",
    "nv_washoe_mail_uocava_k11_rollup",
    "me_absentee_panel_k11_rollup",
    "me_absentee_panel_trajectory_k11_rollup",
    "ut_nvra_panel_k11_rollup",
)

COMPANION_ANSWERS: tuple[str, ...] = (
    "me_absentee_panel_cohorts",
    "ut_nvra_panel_cohorts",
    "nv_washoe_mail_cure_transit",
)

_FORBIDDEN_HOME_RE = re.compile(r"(?:/(?:Users|home)/[^\s\"'<>]+|~/(?:[^\s\"'<>]+))")


def _answer_sql(name: str) -> str:
    return (
        (HERE / "answers" / "tables" / f"{name}.sql")
        .read_text(encoding="utf-8")
        .replace("LEFT ANTI JOIN", "ANTI JOIN")
    )


def _add_duckdb_helpers(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE MACRO regexp_like(text, pattern) AS regexp_matches(text, pattern)")
    con.execute("CREATE MACRO election_day(y) AS CAST(y || '-11-05' AS DATE)")
    con.execute(
        "CREATE MACRO election_kind(e) AS "
        "CASE WHEN lower(coalesce(e, '')) LIKE '%primary%' THEN 2 ELSE 1 END"
    )
    con.execute("CREATE MACRO code(s) AS lower(trim(coalesce(s, '')))")
    con.execute(
        "CREATE MACRO mail_defect(s) AS "
        "CASE WHEN lower(coalesce(s, '')) LIKE '%late%' OR lower(coalesce(s, '')) LIKE '%deadline%' "
        "THEN 'late' WHEN lower(coalesce(s, '')) LIKE '%sign%' THEN 'signature' ELSE 'other' END"
    )
    con.execute("CREATE MACRO town_key(s) AS lower(trim(coalesce(s, '')))")


def test_curated_and_panel_contracts_are_pinned_leak_free_and_zero_overlap() -> None:
    # shadowdocketdata must NOT be duplicated — supreme_court_election_orders already ships it.
    assert (HERE / "sources" / "supreme_court_election_orders.json").is_file()
    assert not list((HERE / "sources").glob("*shadowdocket*"))

    all_new_sources = (*CURATED_TOPIC_SOURCES, *PANEL_K11_SOURCES)
    for stem in all_new_sources:
        path = HERE / "sources" / f"{stem}.json"
        assert path.is_file(), f"Missing contract {path.name}"
        raw_text = path.read_text(encoding="utf-8")
        assert not _FORBIDDEN_HOME_RE.search(raw_text), f"Home path leak in {path.name}"
        doc = json.loads(raw_text)
        assert doc["apiVersion"] == "v3.2.0"
        assert doc["kind"] == "DataContract"
        assert doc["schema"][0]["name"] == stem
        servers = doc.get("servers") or []
        assert len(servers) >= 1
        for srv in servers:
            cfg = next(
                p["value"]
                for p in srv["customProperties"]
                if p.get("vendor") == "ddk" and p.get("property") == "read"
            )
            assert cfg["by_hand"] is True
            assert cfg["format"] == "parquet"
            sha = cfg["sha256"]
            mkey = cfg["mirror_key"]
            m = MIRROR_KEY_RE.fullmatch(mkey)
            assert m is not None and m.group(1) == sha, f"Bad mirror_key in {stem}: {mkey}"

    for ans in COMPANION_ANSWERS:
        sql_path = HERE / "answers" / "tables" / f"{ans}.sql"
        contract_path = HERE / "answers" / "contracts" / f"{ans}.json"
        assert sql_path.is_file() and contract_path.is_file()
        for p in (sql_path, contract_path):
            assert not _FORBIDDEN_HOME_RE.search(p.read_text(encoding="utf-8")), f"Leak in {p.name}"
        cdoc = json.loads(contract_path.read_text(encoding="utf-8"))
        assert "_" not in cdoc["description"]["limitations"], f"Underscore in {ans} limitations"
        if ans == "nv_washoe_mail_cure_transit":
            assert "UOCAVA" not in cdoc["name"]
            assert "UOCAVA" not in cdoc["description"]["purpose"]


def test_all_new_contracts_pass_ddk_check_project_in_temp_stitch(tmp_path: Path) -> None:
    """Prove every new source and companion answer contract passes DDK validation cleanly."""
    # 1. Stitch new source contracts with shared definitions.
    src_root = tmp_path / "src_proj"
    src_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(HERE / "shared", src_root / "shared")
    (src_root / "sources").mkdir(parents=True)
    artifacts: dict[str, object] = {}
    ports: list[dict[str, str]] = []
    output_ports: list[dict[str, str]] = []
    for sh_path in sorted((HERE / "shared").glob("*.json")):
        artifacts[f"shared-{sh_path.stem.replace('_', '-').lower()}"] = {
            "kind": "definition",
            "path": f"shared/{sh_path.name}",
        }
    for stem in (*CURATED_TOPIC_SOURCES, *PANEL_K11_SOURCES):
        doc = json.loads((HERE / "sources" / f"{stem}.json").read_text(encoding="utf-8"))
        (src_root / "sources" / f"{stem}.json").write_text(json.dumps(doc), encoding="utf-8")
        alias = stem.replace("_", "-")
        artifacts[alias] = {
            "kind": "dataset",
            "path": f"sources/{stem}.json",
            "object": stem,
            "catalogId": f"urn:dad-data:dataset:{stem}",
            "role": "source_record",
            "origin": "publisher",
        }
        ports.append(
            {
                "product": "sources",
                "port": stem,
                "direction": "output",
                "version": "1.0.0",
                "dataset": alias,
            }
        )
        output_ports.append({"name": stem, "contractId": doc["id"], "version": "1.0.0"})
    artifacts["sources"] = {"kind": "product", "path": "sources.odps.json"}
    (src_root / "sources.odps.json").write_text(
        json.dumps(
            {
                "apiVersion": "v1.1.0",
                "kind": "DataProduct",
                "id": "urn:dad-data:product:wave2b-sources",
                "version": "1.0.0",
                "name": "Wave 2B Sources",
                "domain": "dad_data",
                "status": "active",
                "description": {"purpose": "Validate Wave 2B source contracts."},
                "team": {"name": "maintainers", "members": [{"username": "ci", "role": "owner"}]},
                "outputPorts": output_ports,
            }
        ),
        encoding="utf-8",
    )
    src_proj = src_root / "project.ddk.json"
    src_proj.write_text(
        json.dumps(
            {
                "specVersion": "0.1",
                "kind": "project",
                "id": "urn:dad-data:wave2b-sources",
                "version": "1.0.0",
                "requiredChecks": [
                    "core.documents",
                    "core.references",
                    "core.datasets",
                    "core.policies",
                ],
                "catalog": {"id": "urn:dad-data:catalog:wave2b-sources", "ports": ports},
                "artifacts": artifacts,
            }
        ),
        encoding="utf-8",
    )
    src_report = check_project(src_proj)
    assert src_report["decision"] == "passed", src_report

    # 2. Stitch new companion answer contracts with shared definitions.
    ans_root = tmp_path / "ans_proj"
    ans_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(HERE / "shared", ans_root / "shared")
    (ans_root / "answers" / "contracts").mkdir(parents=True)
    ans_artifacts: dict[str, object] = {}
    for ans in COMPANION_ANSWERS:
        doc = json.loads(
            (HERE / "answers" / "contracts" / f"{ans}.json").read_text(encoding="utf-8")
        )
        (ans_root / "answers" / "contracts" / f"{ans}.json").write_text(
            json.dumps(doc), encoding="utf-8"
        )
        ans_artifacts[ans.replace("_", "-")] = {
            "kind": "dataset",
            "path": f"answers/contracts/{ans}.json",
            "object": ans,
            "catalogId": f"urn:dad-data:dataset:{ans}",
            "role": "derived",
            "origin": "rule",
        }
    ans_proj = ans_root / "answers.ddk.json"
    ans_proj.write_text(
        json.dumps(
            {
                "specVersion": "0.1",
                "kind": "project",
                "id": "urn:dad-data:wave2b-answers",
                "version": "1.0.0",
                "requiredChecks": [
                    "core.documents",
                    "core.references",
                    "core.datasets",
                    "core.policies",
                ],
                "catalog": {"id": "urn:dad-data:catalog:wave2b-answers"},
                "artifacts": ans_artifacts,
            }
        ),
        encoding="utf-8",
    )
    ans_report = check_project(ans_proj)
    assert ans_report["decision"] == "passed", ans_report


def test_washoe_mail_ballots_by_status_uses_k11_mirror_and_never_sums_suppressed() -> None:
    sql = _answer_sql("mail_ballots_by_status")
    assert "washoe_mail_ballots" not in sql
    assert "voter_hmac" not in sql
    assert "nv_washoe_mail_k11_rollup" in sql

    con = duckdb.connect()
    _add_duckdb_helpers(con)
    con.execute("""
        CREATE TABLE dim_county_2022 AS SELECT '23005' AS county_fips_2022, 'Cumberland County' AS county_name;
        CREATE TABLE mail_elections AS SELECT 'NV' AS "State_Abbr", '2026_general' AS label,
          '2026_general' AS election_id, DATE '2026-11-03' AS election_date, 2026 AS "Year";
        CREATE TABLE nv_washoe_mail_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'NV', '32031', '2026_general', 'Mail', 'Accepted', 100, 95, false, 'none'),
          (2026, 'NV', '32031', '2026_general', 'Mail', 'Rejected', 20, 20, false, 'none'),
          -- Planted negative control: k_suppressed = true WITH leaky non-null count MUST become NULL!
          (2026, 'NV', '32031', '2026_general', 'Mail', 'Signature Cure Needed', 7, 7, true, 'k11_suppressed'),
          (2026, 'NV', '32031', '2026_general', 'Drop Box', 'Returned', 50, 50, false, 'none'),
          (2026, 'NV', '32031', '2026_general', 'ALL_SUPPRESSED', 'ALL_SUPPRESSED', 9, 9, true, 'k11_suppressed')
        ) t("Year", "State_Abbr", county_fips_2022, election, voting_method, ballot_status, ballot_records, distinct_voters, k_suppressed, suppression_kind);
        CREATE TABLE maine_ballots_by_county ("Year" INT, county_fips_2022 VARCHAR, municipality VARCHAR, rec_type VARCHAR, issued_type VARCHAR, req_type VARCHAR, ballot_type VARCHAR, ballot_status VARCHAR, rejection_reason VARCHAR, ballot_count DOUBLE);
        CREATE TABLE georgia_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, county_name VARCHAR, ballot_style VARCHAR, ballot_status VARCHAR, status_reason VARCHAR, voter_count DOUBLE);
        CREATE TABLE pa_mail_ballots_by_status ("Year" INT, county_fips_2022 VARCHAR, county_name VARCHAR, application VARCHAR, status VARCHAR, reason VARCHAR, ballots DOUBLE);
    """)
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {sql}")

    # Suppressed Signature Cure Needed row (planted count=7) MUST stay NULL and never add to sums!
    res = con.execute("""
        SELECT sum(ballots) FILTER (WHERE is_counted),
               sum(ballots) FILTER (WHERE is_rejected),
               sum(ballots) FILTER (WHERE is_cure_pending),
               sum(ballots) FILTER (WHERE is_excluded_dropbox),
               count(*) FILTER (WHERE is_cure_pending AND ballots IS NULL)
        FROM mail_ballots_by_status
        WHERE "State_Abbr" = 'NV'
    """).fetchone()
    # ALL_SUPPRESSED rollover row forces gives_rejected false so is_rejected stays NULL (never hides suppressed rejections).
    assert res == (95.0, None, None, 50.0, 1)
    # Zero rows from ALL_SUPPRESSED leak into mail_ballots_by_status.
    assert (
        con.execute("SELECT count(*) FROM mail_ballots_by_status WHERE ballots = 9.0").fetchone()[0]
        == 0
    )


def test_washoe_rejected_ballots_are_unknown_where_its_file_gives_no_number() -> None:
    """In November 2026, 360 returned ballots weren't counted, and the file gives no number of rejected ones."""
    con = duckdb.connect()
    _add_duckdb_helpers(con)
    con.execute("""
        CREATE TABLE mail_elections AS SELECT * FROM (VALUES
          ('NV', '2024_general', '2024_general', DATE '2024-11-05', 2024),
          ('NV', '2026_primary', '2026_primary', DATE '2026-06-09', 2026),
          ('NV', '2026_general', '2026_general', DATE '2026-11-03', 2026),
          ('NV', '2028_general', '2028_general', DATE '2028-11-07', 2028)
        ) t("State_Abbr", label, election_id, election_date, "Year");
        CREATE TABLE nv_washoe_mail_k11_rollup AS SELECT * FROM (VALUES
          (2024, '32031', '2024_general', 'Mail', 'Accepted', 95, false),
          (2024, '32031', '2024_general', 'Mail', 'Rejected', 20, false),
          (2024, '32031', '2024_general', 'Mail_UOCAVA', 'Accepted', 30, false),
          (2026, '32031', '2026_primary', 'Mail', 'Accepted', 95, false),
          (2026, '32031', '2026_primary', 'Mail', 'Rejected', NULL, true),
          (2026, '32031', '2026_general', 'Mail', 'Accepted', 95, false),
          (2026, '32031', '2026_general', 'Mail', 'Signature Cure Needed', 20, false),
          (2028, '32031', '2028_general', 'Mail', 'Accepted', 95, false),
          (2028, '32031', '2028_general', 'Mail', 'ALL_SUPPRESSED', NULL, true)
        ) t("Year", county_fips_2022, election, voting_method, ballot_status, distinct_voters, k_suppressed);
    """)
    nevada = _answer_sql("mail_ballots_by_status").split("), maine AS (")[0]
    rows = con.execute(f"""
        {nevada})
        SELECT election_id, mail_channel, sum(CASE WHEN is_returned THEN ballots END),
               sum(CASE WHEN is_rejected THEN ballots WHEN NOT is_rejected THEN 0 END)
        FROM nevada_ballots GROUP BY 1, 2 ORDER BY 1, 2
    """).fetchall()
    assert rows == [
        ("2024_general", "domestic_mail", 115.0, 20.0),
        ("2024_general", "uocava_mail", 30.0, 0.0),
        ("2026_general", "domestic_mail", 115.0, None),
        ("2026_primary", "domestic_mail", 95.0, None),
        ("2028_general", "domestic_mail", 95.0, None),
    ]


def test_washoe_mailed_to_accepted_transition_counted_once_end_to_end(tmp_path: Path) -> None:
    """P0-2 planted regression: multi-snapshot Mailed -> Accepted transitions NEVER 2x inflate."""
    import pyarrow as pa

    from tools.panel_k11_rollups.exporters import export_nv_washoe_rollups

    # Plant 15 voters who each have BOTH an early Mailed snapshot AND a later Accepted snapshot
    # (plus a signature_cure row that must be excluded), plus 12 voters who remained Mailed only.
    rows: list[dict[str, object]] = []
    for i in range(15):
        vh = f"{i + 1:064x}"
        rows.append(
            {
                "voter_hmac": vh,
                "state_abbr": "NV",
                "county_fips_2022": "32031",
                "election": "2026_general",
                "report_type": "mail_ballot_detail",
                "last_snapshot_date": "2026-10-15",
                "uocava_flag": False,
                "voting_method": "Mail",
                "ballot_status": "Mailed",
                "cure_status": "NONE",
                "ballot_mail_date": "2026-10-10",
                "ballot_returned_date": None,
            }
        )
        rows.append(
            {
                "voter_hmac": vh,
                "state_abbr": "NV",
                "county_fips_2022": "32031",
                "election": "2026_general",
                "report_type": "mail_ballot_detail",
                "last_snapshot_date": "2026-11-03",
                "uocava_flag": False,
                "voting_method": "Mail",
                "ballot_status": "Accepted",
                "cure_status": "NONE",
                "ballot_mail_date": "2026-10-10",
                "ballot_returned_date": "2026-10-25",
            }
        )
        # Non-detail report_type row for the same voter must be ignored!
        rows.append(
            {
                "voter_hmac": vh,
                "state_abbr": "NV",
                "county_fips_2022": "32031",
                "election": "2026_general",
                "report_type": "signature_cure",
                "last_snapshot_date": "2026-11-04",
                "uocava_flag": False,
                "voting_method": "Mail",
                "ballot_status": "Signature Cure Needed",
                "cure_status": "CURE_NEEDED",
                "ballot_mail_date": "2026-10-10",
                "ballot_returned_date": "2026-10-25",
            }
        )
    for i in range(12):
        vh = f"{i + 100:064x}"
        rows.append(
            {
                "voter_hmac": vh,
                "state_abbr": "NV",
                "county_fips_2022": "32031",
                "election": "2026_general",
                "report_type": "mail_ballot_detail",
                "last_snapshot_date": "2026-10-15",
                "uocava_flag": False,
                "voting_method": "Mail",
                "ballot_status": "Mailed",
                "cure_status": "NONE",
                "ballot_mail_date": "2026-10-10",
                "ballot_returned_date": None,
            }
        )

    panel_pq = tmp_path / "nv_washoe_mail_panel.parquet"
    pq.write_table(pa.Table.from_pylist(rows), panel_pq)
    out_dir = tmp_path / "out"
    export_nv_washoe_rollups(panel_pq, out_dir)

    ms_pq = out_dir / "nv_washoe_election_method_status_k11.parquet"
    ms_rows = {r["ballot_status"]: r for r in pq.read_table(ms_pq).to_pylist()}
    # 15 Accepted + 12 Mailed = 27 total unique voters (NOT 15 + 27 = 42!)
    assert ms_rows["Accepted"]["distinct_voters"] == 15
    assert ms_rows["Mailed"]["distinct_voters"] == 12
    assert ms_rows["Accepted"]["ballot_records"] == 15
    assert ms_rows["Mailed"]["ballot_records"] == 12

    # Feed directly into answers/tables/mail_ballots_by_status.sql and verify total = 27 (1x)!
    con = duckdb.connect()
    _add_duckdb_helpers(con)
    con.execute(
        f"""
        CREATE TABLE dim_county_2022 (county_fips_2022 VARCHAR, county_name VARCHAR);
        CREATE TABLE mail_elections AS SELECT 'NV' AS "State_Abbr", '2026_general' AS label,
          '2026_general' AS election_id, DATE '2026-11-03' AS election_date, 2026 AS "Year";
        CREATE TABLE nv_washoe_mail_k11_rollup AS
          SELECT TRY_CAST(left(election, 4) AS BIGINT) AS "Year", state_abbr AS "State_Abbr",
                 county_fips_2022, election, voting_method, ballot_status,
                 ballot_records, distinct_voters, k_suppressed, suppression_kind
          FROM read_parquet('{ms_pq}');
        CREATE TABLE maine_ballots_by_county ("Year" INT, county_fips_2022 VARCHAR, municipality VARCHAR, rec_type VARCHAR, issued_type VARCHAR, req_type VARCHAR, ballot_type VARCHAR, ballot_status VARCHAR, rejection_reason VARCHAR, ballot_count DOUBLE);
        CREATE TABLE georgia_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, county_name VARCHAR, ballot_style VARCHAR, ballot_status VARCHAR, status_reason VARCHAR, voter_count DOUBLE);
        CREATE TABLE pa_mail_ballots_by_status ("Year" INT, county_fips_2022 VARCHAR, county_name VARCHAR, application VARCHAR, status VARCHAR, reason VARCHAR, ballots DOUBLE);
        """
    )
    con.execute(f"CREATE TABLE mail_ballots_by_status AS {_answer_sql('mail_ballots_by_status')}")
    totals = con.execute(
        """
        SELECT sum(ballots) FILTER (WHERE is_requested),
               sum(ballots) FILTER (WHERE is_mailed),
               sum(ballots) FILTER (WHERE is_counted)
        FROM mail_ballots_by_status WHERE "State_Abbr" = 'NV'
        """
    ).fetchone()
    assert totals == (27.0, 27.0, 15.0)


def test_me_and_ut_panel_cohorts_zero_double_counting_and_fail_closed_masking() -> None:
    # Verify state_mail_ballots.sql & state_removals.sql never reference panel tables!
    smb_sql = _answer_sql("state_mail_ballots")
    sr_sql = _answer_sql("state_removals")
    assert "me_absentee_panel" not in smb_sql
    assert "ut_nvra_panel" not in sr_sql

    con = duckdb.connect()
    _add_duckdb_helpers(con)
    con.execute("""
        -- Official tables feeding state_mail_ballots & state_removals
        CREATE TABLE california_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, vbm_issued DOUBLE, vbm_returned DOUBLE, vbm_accepted DOUBLE, vbm_rejected DOUBLE);
        CREATE TABLE pennsylvania_mail_totals ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, total_ballots DOUBLE, returned_ballots DOUBLE, recorded_ballots DOUBLE, cancelled_ballots DOUBLE);
        CREATE TABLE pennsylvania_mail_requests ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE nv_mail ("Year" INT, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE, accepted DOUBLE, rejected DOUBLE, cured DOUBLE);
        CREATE TABLE ut_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE, not_cured DOUBLE, not_curable DOUBLE, challenged DOUBLE);
        CREATE TABLE or_mail ("Year" INT, county_fips_2022 VARCHAR, returned DOUBLE);
        CREATE TABLE nc_mail ("Year" INT, county_fips_2022 VARCHAR, request VARCHAR, status VARCHAR, ballots DOUBLE);
        CREATE TABLE mail_ballot_totals ("Year" INT, election_id VARCHAR, "State_Abbr" VARCHAR, county_fips_2022 VARCHAR, mail_channel VARCHAR, requested DOUBLE, mailed DOUBLE, returned DOUBLE, counted DOUBLE, rejected DOUBLE, cured DOUBLE);
        CREATE TABLE georgia_mail_ballots ("Year" INT, county_fips_2022 VARCHAR, ballot_style VARCHAR, ballot_status VARCHAR, status_reason VARCHAR, voter_count DOUBLE);
        CREATE TABLE oh_mail ("Year" INT, county_fips_2022 VARCHAR, is_sent INT, is_returned INT, ballots DOUBLE);
        CREATE TABLE wi_mail (as_of_date VARCHAR, county_fips_2022 VARCHAR, sent DOUBLE, returned DOUBLE);
        CREATE TABLE wa_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, returned DOUBLE, accepted DOUBLE, rejected DOUBLE);
        CREATE TABLE nj_mail ("Year" INT, county_fips_2022 VARCHAR, election VARCHAR, accepted DOUBLE);
        CREATE TABLE maine_ballots_by_county AS SELECT * FROM (VALUES
          (2026, '23001', 'MA', 'MV', 'ACT', '', 5000.0)
        ) t("Year", county_fips_2022, rec_type, issued_type, ballot_status, rejection_reason, ballot_count);

        CREATE TABLE wi_list_maintenance ("Year" INT, is_multi_county BOOLEAN, county_fips_2022 VARCHAR, municipality VARCHAR, total_deactivated DOUBLE, no_response DOUBLE);
        CREATE TABLE split_cities (is_main BOOLEAN, place_id VARCHAR, city_name VARCHAR, county_fips_2022 VARCHAR);
        CREATE TABLE tn_sixmonth_purge ("Year" INT, county_fips_2022 VARCHAR, purge_total DOUBLE, purge_inactive DOUBLE);
        CREATE TABLE ut_nvra_monthly AS SELECT * FROM (VALUES
          (2026, '49003', 'voters_removed', 'inactive_no_vote', 420.0)
        ) t("Year", county_fips_2022, record_category, removal_reason, record_count);

        -- Separate incremental_panel_only tables (including planted suppressed & bad-guard rows!)
        CREATE TABLE me_absentee_panel_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'ME', '2026-11-03', '23001', 'ACT', 'D', 'NONE_OR_ACCEPTED', 3000, false, 'none', 'county_x_ballot_status_x_party_x_status_reason', 'do_not_union_with_me_absentee_summary'),
          (2026, 'ME', '2026-11-03', '23001', 'REJ', 'G', 'BAD_SIG', 6, true, 'k11_suppressed', 'county_x_ballot_status_x_party_x_status_reason', 'do_not_union_with_me_absentee_summary'),
          (2026, 'ME', '2026-11-03', '23001', 'ACT', 'R', 'NONE_OR_ACCEPTED', 9999, false, 'none', 'county_x_ballot_status_x_party_x_status_reason', 'BAD_GUARD_MUST_DROP')
        ) t("Year", "State_Abbr", snapshot_date, county_fips_2022, ballot_status, party, status_reason, panel_ballot_records, k_suppressed, suppression_kind, panel_only_dimension, gold_overlap_guard);

        CREATE TABLE me_absentee_panel_trajectory_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'ME', '2026-11-03', '23001', 'ACT', 5000, false, 'none', 'snapshot_date_trajectory', 'do_not_union_with_me_absentee_summary')
        ) t("Year", "State_Abbr", snapshot_date, county_fips_2022, ballot_status, panel_ballot_records, k_suppressed, suppression_kind, panel_only_dimension, gold_overlap_guard);

        CREATE TABLE ut_nvra_panel_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'UT', '49003', '2026-06-01', 'voters_removed_public', 150, false, 'none', 'county_x_snapshot_date_x_removal_reason_cohort', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49003', '2026-06-01', 'voters_removed_private', 5, true, 'k11_suppressed', 'county_x_snapshot_date_x_removal_reason_cohort', 'do_not_union_with_ut_nvra_monthly'),
          (2026, 'UT', '49003', '2026-07-01', 'voters_removed_public', 8888, false, 'none', 'county_x_snapshot_date_x_removal_reason_cohort', 'BAD_GUARD_MUST_DROP')
        ) t("Year", "State_Abbr", county_fips_2022, snapshot_date, removal_reason, panel_removal_records, k_suppressed, suppression_kind, panel_only_dimension, gold_overlap_guard);

        CREATE TABLE nv_washoe_mail_cure_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'NV', '32031', '2026_primary', 'CURED', 987, 940, false, 'none'),
          (2026, 'NV', '32031', '2026_general', 'CURED', 5, 5, true, 'k11_suppressed')
        ) t("Year", "State_Abbr", county_fips_2022, election, cure_status, ballot_records, distinct_voters, k_suppressed, suppression_kind);
        CREATE TABLE nv_washoe_mail_transit_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'NV', '32031', '2026_general', '4_7_days', 13731, 13338, false, 'none'),
          (2026, 'NV', '32031', '2026_general', '31_plus_days', 4, 4, true, 'k11_suppressed')
        ) t("Year", "State_Abbr", county_fips_2022, election, transit_day_bucket, ballot_records, distinct_voters, k_suppressed, suppression_kind);
        CREATE TABLE nv_washoe_mail_uocava_k11_rollup AS SELECT * FROM (VALUES
          (2026, 'NV', '32031', '2026_general', 'true', 6355, 3510, false, 'none')
        ) t("Year", "State_Abbr", county_fips_2022, election, uocava_flag, ballot_records, distinct_voters, k_suppressed, suppression_kind);
    """)

    # 1. Existing state_mail_ballots and state_removals totals stay strictly unchanged!
    me_official = con.execute(
        f"SELECT state_admin_mail_accepted FROM ({smb_sql}) WHERE state_admin_mail_source = 'me_absentee'"
    ).fetchone()
    assert me_official == (5000.0,)
    ut_official = con.execute(
        f"SELECT state_nvra_removals_total FROM ({sr_sql}) WHERE county_source = 'ut_nvra'"
    ).fetchone()
    assert ut_official == (420.0,)

    # 2. Companion ME table enforces overlap guard and masks k_suppressed=true to NULL!
    me_cohorts = con.execute(
        f"SELECT cohort_view, party, panel_ballot_records, k_suppressed FROM ({_answer_sql('me_absentee_panel_cohorts')}) ORDER BY 1, 2"
    ).fetchall()
    assert me_cohorts == [
        ("county_party_status_reason", "D", 3000, False),
        ("county_party_status_reason", "G", None, True),
        ("snapshot_trajectory", "ALL_PARTIES_UNSPLIT", 5000, False),
    ]

    # 3. Companion UT table enforces overlap guard and masks both the primary suppressed row and its
    # complementary sibling in a 2-cell county-month so Utah's published monthly total cannot reveal 5!
    ut_cohorts = con.execute(
        f"SELECT removal_reason, panel_removal_records, k_suppressed FROM ({_answer_sql('ut_nvra_panel_cohorts')}) ORDER BY 1"
    ).fetchall()
    assert ut_cohorts == [
        ("voters_removed_private", None, True),
        ("voters_removed_public", None, True),
    ]

    # 4. Companion Washoe cure/transit/uocava table masks k_suppressed=true to NULL!
    nv_ct = con.execute(
        f"SELECT metric_kind, metric_value, ballot_records, distinct_voters, k_suppressed "
        f"FROM ({_answer_sql('nv_washoe_mail_cure_transit')}) ORDER BY 1, 2, 5"
    ).fetchall()
    assert nv_ct == [
        ("cure_status", "CURED", 987, 940, False),
        ("cure_status", "CURED", None, None, True),
        ("transit_bucket", "31_plus_days", None, None, True),
        ("transit_bucket", "4_7_days", 13731, 13338, False),
        ("uocava_flag", "true", 6355, 3510, False),
    ]


@pytest.mark.skipif(
    not (WAVE2B_CACHE.is_dir() and PANEL_K11_CACHE.is_dir()),
    reason="Local Wave 2B / Wave 1C mirror cache not present in CI",
)
def test_local_cached_mirrors_match_contract_sha256_and_size_caps() -> None:
    for stem in CURATED_TOPIC_SOURCES:
        doc = json.loads((HERE / "sources" / f"{stem}.json").read_text(encoding="utf-8"))
        cfg = doc["servers"][0]["customProperties"][0]["value"]
        fname = cfg["mirror_key"].rsplit("/", 1)[-1]
        pq_path = WAVE2B_CACHE / fname
        assert pq_path.is_file(), f"Missing local mirror {pq_path.name}"
        assert pq_path.stat().st_size <= 5_000_000
        assert hashlib.sha256(pq_path.read_bytes()).hexdigest() == cfg["sha256"]
        assert pq.read_table(pq_path).num_rows >= 1

    for stem in PANEL_K11_SOURCES:
        doc = json.loads((HERE / "sources" / f"{stem}.json").read_text(encoding="utf-8"))
        cfg = doc["servers"][0]["customProperties"][0]["value"]
        fname = cfg["mirror_key"].rsplit("/", 1)[-1]
        pq_path = PANEL_K11_CACHE / fname
        assert pq_path.is_file(), f"Missing local panel mirror {pq_path.name}"
        assert pq_path.stat().st_size <= 5_000_000
        assert hashlib.sha256(pq_path.read_bytes()).hexdigest() == cfg["sha256"]
        assert pq.read_table(pq_path).num_rows >= 1
