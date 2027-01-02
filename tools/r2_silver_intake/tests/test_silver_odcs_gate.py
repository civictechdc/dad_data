"""Tests for Stream 1D: native DDK ODCS gate, silver_receipt.v2, and declarative overrides."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from ddk.odcs_sql_runner import compile_contract_quality_counters
import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.common import (
    ENCLAVE_CLASSIFICATION,
    RECEIPT_VERSION_V2,
    stamp_parquet_receipt,
    verify_parquet_receipt,
    write_parquet_with_receipt,
)
from r2_silver_intake.intake.adapters.cvr_canonical import (
    CVR_CANONICAL_ARROW_SCHEMA,
    CVR_CANONICAL_COLUMNS,
)
from r2_silver_intake.intake.adapters.enr import (
    ELECTION_RESULTS_ARROW_SCHEMA,
    ELECTION_RESULTS_COLUMNS,
)
from r2_silver_intake.intake.adapters.geojson import (
    GEOJSON_FEATURES_ARROW_SCHEMA,
    GEOJSON_FEATURES_COLUMNS,
)
from r2_silver_intake.intake.adapters.pdf_tables import (
    PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
    PDF_DOCUMENT_SUMMARY_COLUMNS,
    PDF_TABLE_ROWS_ARROW_SCHEMA,
    PDF_TABLE_ROWS_COLUMNS,
)
from r2_silver_intake.intake.overrides import (
    load_intake_overrides,
    match_intake_override,
)
from r2_silver_intake.intake.silver_odcs_gate import (
    CONTRACTS_DIR,
    SILVER_FAMILY_TARGETS,
    load_silver_contracts,
    run_silver_odcs_quality_gate,
)
from r2_silver_intake.intake.silver_odcs_gate import main as gate_main
from r2_silver_intake.intake.writers import write_silver_parquet


def _sample_enr_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "vendor": "enhanced_voting",
        "source_r2_key": "raw/ga/enr.json",
        "source_sha256": "a" * 64,
        "source_trust": "official_or_primary",
        "election_name": "2024 General",
        "election_date": "2024-11-05",
        "state_abbr": "GA",
        "jurisdiction_name": "Fulton County",
        "precinct_name": "",
        "contest_id": "C1",
        "contest_name": "President",
        "contest_type": "Candidate",
        "vote_for": 1,
        "choice_id": "CH1",
        "choice_name": "Candidate A",
        "party": "DEM",
        "vote_type": "Election Day",
        "votes": 100,
        "precincts_participating": 10,
        "precincts_reported": 10,
        "vendor_total_votes": 100,
        "is_virtual_precinct": False,
        "jurisdiction_level": "county",
        "is_summary": False,
    }
    base.update(overrides)
    return base


def _sample_cvr_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "vendor_format": "dominion_json",
        "source_r2_key": "raw/co/cvr.json",
        "source_sha256": "b" * 64,
        "source_trust": "official_or_primary",
        "reconciled_vs_official": True,
        "jurisdiction_name": "Boulder County",
        "election_label": "2024 General",
        "precinct_name": "P01",
        "ballot_type": "Mail",
        "contest_name": "President",
        "selection_name": "Candidate A",
        "party": "DEM",
        "is_overvote": False,
        "is_undervote": False,
        "is_writein": False,
        "votes": 50,
    }
    base.update(overrides)
    return base


def _sample_geojson_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_r2_key": "raw/nc/precincts.geojson",
        "source_sha256": "c" * 64,
        "feature_index": 0,
        "feature_id": "f0",
        "geometry_type": "Point",
        "lon_min": -78.6,
        "lat_min": 35.7,
        "lon_max": -78.6,
        "lat_max": 35.7,
        "centroid_lon": -78.6,
        "centroid_lat": 35.7,
        "coords_valid": True,
        "properties_json": '{"name":"P1"}',
        "geometry_json": '{"type":"Point","coordinates":[-78.6,35.7]}',
    }
    base.update(overrides)
    return base


def _sample_pdf_summary_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_r2_key": "raw/co/audit.pdf",
        "source_sha256": "d" * 64,
        "source_group": "tier18_audits",
        "source_trust": "official_or_primary",
        "doc_category": "post_election_audit",
        "page_count": 4,
        "extracted_pages": 4,
        "mean_chars_per_page": 500.0,
        "needs_ocr": False,
        "pii_flagged": False,
        "detected_years_json": '["2024"]',
        "table_rows_extracted": 1,
        "title_preview": "2024 Audit Report",
        "extractor_tool": "poppler-pdftotext-layout",
        "complete": True,
        "truncated": False,
        "pages_total": 4,
        "pages_processed": 4,
        "incomplete_pages": [],
        "timed_out_pages": [],
        "unreadable_pages": [],
        "page_failure_status": "none",
    }
    base.update(overrides)
    return base


def _sample_pdf_table_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "source_r2_key": "raw/co/audit.pdf",
        "source_sha256": "d" * 64,
        "source_group": "tier18_audits",
        "source_trust": "official_or_primary",
        "doc_category": "post_election_audit",
        "page_num": 1,
        "row_index": 1,
        "label_col": "Adams County",
        "cells_json": '["Adams County", "100"]',
        "numeric_values_json": "[100.0]",
        "is_subtotal_row": False,
    }
    base.update(overrides)
    return base


def _sample_derived_row(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "derived_table_id": "turnout_county_2024",
        "state": "GA",
        "geo_grain": "county",
        "geo_id": "13121",
        "k_min": 11,
        "asserted": False,
        "source_trust": "official_or_primary",
        "rule_registry_version": "derived_rules@1.0.0",
        "ballots_cast": 150,
    }
    base.update(overrides)
    return base


def _write_clean_silver_tree(root: Path) -> None:
    write_silver_parquet(
        pd.DataFrame([_sample_enr_row()]),
        root / "enr" / "enr_clean.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=["https://example.gov/enr.json"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_cvr_row()]),
        root / "cvr_canonical" / "cvr_clean.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["https://example.gov/cvr.json"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_geojson_row()]),
        root / "geojson" / "geo_clean.parquet",
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=["https://example.gov/precincts.geojson"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_summary_row()]),
        root / "pdf_reports" / "pdf_summary_clean.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_table_row()]),
        root / "pdf_reports" / "pdf_tables_clean.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_derived_row()]),
        root / "derived" / "derived_clean.parquet",
        expected_columns=list(_sample_derived_row().keys()),
        source_urls=["https://example.gov/derived.parquet"],
    )


def test_native_ddk_compiles_all_four_family_contracts() -> None:
    contracts = load_silver_contracts(CONTRACTS_DIR)
    assert len(contracts) == 5
    for target in SILVER_FAMILY_TARGETS:
        compiled = compile_contract_quality_counters(
            contracts[target.contract_filename],
            table_name=target.table_name,
            dialect="duckdb",
        )
        assert compiled["unmapped"] == []
        assert len(compiled["rules"]) >= 1
        assert len(compiled["queries"]) >= 1

    pdf_raw = (CONTRACTS_DIR / "silver_pdf_reports.odcs.json").read_text(encoding="utf-8")
    assert "regexp_like" not in pdf_raw
    assert pdf_raw.count("regexp_matches(") == 2


def test_clean_silver_tree_passes_gate_and_conformance(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    _write_clean_silver_tree(silver_root)
    receipt = run_silver_odcs_quality_gate(
        tmp_path,
        engine="duckdb-python",
        require_all_families=True,
    )
    assert receipt["verdict"] == "PASS", receipt["failures"]
    assert receipt["targets_checked"] == 6
    assert receipt["unmapped_rule_count"] == 0
    assert receipt["missing_rule_ids"] == []
    assert receipt["ddk_conformance"]["available"] is True
    assert receipt["ddk_conformance"]["decision"] == "passed"


@pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
def test_gate_passes_on_duckdb_cli_engine(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    _write_clean_silver_tree(silver_root)
    receipt = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-cli",
        require_all_families=True,
    )
    assert receipt["verdict"] == "PASS", receipt["failures"]
    assert receipt["engine"] == "duckdb-cli"


def test_pdf_reports_regexp_matches_catches_fffd_and_controls(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    _write_clean_silver_tree(silver_root)
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_summary_row(title_preview="bad\ufffdpreview")]),
        silver_root / "pdf_reports" / "pdf_summary_bad_fffd.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/bad.pdf"],
    )
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_table_row(label_col="Row\x01Ctrl")]),
        silver_root / "pdf_reports" / "pdf_tables_bad_ctrl.parquet",
        expected_columns=PDF_TABLE_ROWS_COLUMNS,
        arrow_schema=PDF_TABLE_ROWS_ARROW_SCHEMA,
        source_urls=["https://example.gov/bad.pdf"],
    )
    receipt = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-python",
        families=["pdf_reports"],
    )
    assert receipt["verdict"] == "FAIL"
    failed_ids = {f["check_id"] for f in receipt["failures"]}
    assert "pdf-summary-no-control-or-replacement-chars" in failed_ids
    assert "pdf-tables-no-control-or-replacement-chars" in failed_ids


def test_union_by_name_handles_differing_column_counts(tmp_path: Path) -> None:
    """File 1 has 22 ENR cols; File 2 appends jurisdiction_level + is_summary (24 cols)."""
    silver_root = tmp_path / "silver" / "v1"
    enr_dir = silver_root / "enr"
    enr_dir.mkdir(parents=True)
    v1_df = pd.DataFrame([_sample_enr_row(choice_id="CH1", votes=100, vendor_total_votes=100)])
    pq.write_table(pa.Table.from_pandas(v1_df, preserve_index=False), enr_dir / "enr_v1.parquet")

    v2_row = _sample_enr_row(
        choice_id="CH2",
        votes=50,
        vendor_total_votes=50,
        jurisdiction_level="county",
        is_summary=False,
    )
    v2_df = pd.DataFrame([v2_row])
    pq.write_table(pa.Table.from_pandas(v2_df, preserve_index=False), enr_dir / "enr_v2.parquet")

    receipt = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-python",
        families=["enr"],
    )
    assert receipt["verdict"] == "PASS", receipt["failures"]
    assert receipt["families"]["enr"]["tables"]["silver_enr"]["total_rule_count"] >= 1


def test_planted_defects_fail_closed_across_all_families(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    _write_clean_silver_tree(silver_root)
    # 1. ENR negative votes
    write_silver_parquet(
        pd.DataFrame([_sample_enr_row(choice_id="NEG", votes=-5, vendor_total_votes=-5)]),
        silver_root / "enr" / "enr_neg.parquet",
        expected_columns=ELECTION_RESULTS_COLUMNS,
        arrow_schema=ELECTION_RESULTS_ARROW_SCHEMA,
        source_urls=["https://example.gov/neg.json"],
    )
    # 2. CVR unverified mirror claiming reconciled_vs_official = True
    write_silver_parquet(
        pd.DataFrame(
            [
                _sample_cvr_row(
                    source_trust="unverified_third_party_mirror",
                    reconciled_vs_official=True,
                )
            ]
        ),
        silver_root / "cvr_canonical" / "cvr_bad_mirror.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=["https://example.org/mirror.json"],
    )
    # 3. PDF summary pii_flagged = True
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_summary_row(pii_flagged=True)]),
        silver_root / "pdf_reports" / "pdf_summary_pii.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/pii.pdf"],
    )
    # 4. GeoJSON coords_valid = True with out-of-bounds WGS84 StatePlane coordinates
    write_silver_parquet(
        pd.DataFrame([_sample_geojson_row(lon_min=2_000_000.0, lon_max=2_000_500.0)]),
        silver_root / "geojson" / "geo_bad_bounds.parquet",
        expected_columns=GEOJSON_FEATURES_COLUMNS,
        arrow_schema=GEOJSON_FEATURES_ARROW_SCHEMA,
        source_urls=["https://example.gov/bad.geojson"],
    )
    receipt = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-python",
        require_all_families=True,
    )
    assert receipt["verdict"] == "FAIL"
    failed_ids = {f["check_id"] for f in receipt["failures"]}
    assert "enr-votes-non-negative" in failed_ids
    assert "cvr-no-unverified-mirror-reconciled" in failed_ids
    assert "pdf-summary-no-pii-flagged" in failed_ids
    assert "geojson-wgs84-bounds-when-valid" in failed_ids


def test_unified_receipt_v2_pandas_pyarrow_duckdb_copy_and_privacy(tmp_path: Path) -> None:
    conservation = {
        "raw_rows": 10,
        "silver_rows": 2,
        "banner_rows": 1,
        "header_rows": 1,
        "footer_rows": 0,
        "blank_rows": 6,
        "bad_rows": 0,
        "archive_members_total": 45,
        "archive_members_ingested": 45,
        "archive_members_skipped": 0,
        "skipped_members_summary": [],
    }
    # 1. Pandas write_silver_parquet
    df = pd.DataFrame({"state": ["DC", "VA"], "votes": [10, 20]})
    pq_pd, rec_pd = write_silver_parquet(
        df,
        tmp_path / "pd.parquet",
        expected_columns=["state", "votes"],
        source_urls=["https://example.gov/dc.csv"],
        raw_sha256={"raw/dc.csv": "1" * 64},
        parser_version="1.2.0",
        adapter_id="tabular",
        conservation=conservation,
        silver_r2_key="silver/v1/tabular/pd.parquet",
    )
    r_pd = json.loads(rec_pd.read_text(encoding="utf-8"))
    for key in (
        "artifact",
        "row_count",
        "rows",
        "col_count",
        "size_bytes",
        "bytes",
        "parquet_sha256",
        "sha256",
        "md5",
        "raw_sha256",
        "source_urls",
        "entity_grain",
        "tier",
        "generated_at_utc",
        "silver_r2_key",
    ):
        assert key in r_pd
    assert r_pd["receipt_version"] == RECEIPT_VERSION_V2
    assert r_pd["visibility"] == "public"
    assert r_pd["parser_version"] == "1.2.0"
    assert r_pd["adapter_id"] == "tabular"
    assert r_pd["raw_input_sha256"] == {"raw/dc.csv": "1" * 64}
    assert r_pd["conservation"] == conservation
    assert r_pd["rows"] == r_pd["row_count"] == 2
    assert r_pd["bytes"] == r_pd["size_bytes"] == pq_pd.stat().st_size
    assert r_pd["sha256"] == r_pd["parquet_sha256"]
    assert verify_parquet_receipt(pq_pd)["receipt_version"] == RECEIPT_VERSION_V2

    # 2. PyArrow Table via write_parquet_with_receipt
    tbl = pa.table({"state": ["MD", "DE"], "votes": [30, 40]})
    pq_pa, rec_pa = write_parquet_with_receipt(
        tbl,
        tmp_path / "pa.parquet",
        source_urls=["https://example.gov/md.csv"],
        entity_grain="voter_aggregate",
        tier="C",
        raw_sha256="2" * 64,
        parser_version="2.0.0",
        adapter_id="census_cd_pl",
    )
    r_pa = json.loads(rec_pa.read_text(encoding="utf-8"))
    assert r_pa["receipt_version"] == RECEIPT_VERSION_V2
    assert r_pa["row_count"] == 2
    assert r_pa["adapter_id"] == "census_cd_pl"
    assert verify_parquet_receipt(pq_pa)["parser_version"] == "2.0.0"

    # 3. DuckDB COPY + stamp_parquet_receipt
    ddb_pq = tmp_path / "ddb.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            f"COPY (SELECT 'NC' AS state, 99 AS votes) TO '{ddb_pq}' "
            "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )
    finally:
        con.close()
    _, rec_ddb = stamp_parquet_receipt(
        ddb_pq,
        source_urls=["https://example.gov/nc.zip"],
        raw_sha256="3" * 64,
        parser_version="1.0.0",
        adapter_id="duckdb_stream",
        conservation={"raw_rows": 1, "silver_rows": 1},
    )
    r_ddb = json.loads(rec_ddb.read_text(encoding="utf-8"))
    assert r_ddb["receipt_version"] == RECEIPT_VERSION_V2
    assert r_ddb["row_count"] == 1
    assert r_ddb["conservation"]["bad_rows"] == 0
    assert verify_parquet_receipt(ddb_pq)["adapter_id"] == "duckdb_stream"

    # 4. Private visibility skips PII guard & stamps enclave_classification
    pii_df = pd.DataFrame({"voter_id": ["V1"], "first_name": ["Alice"]})
    with pytest.raises(ValueError, match="PII guard"):
        write_silver_parquet(
            pii_df,
            tmp_path / "public_pii.parquet",
            expected_columns=["voter_id", "first_name"],
            source_urls=["https://example.gov/vf.zip"],
            visibility="public",
        )
    priv_pq, priv_rec = write_silver_parquet(
        pii_df,
        tmp_path / "private_vf.parquet",
        expected_columns=["voter_id", "first_name"],
        source_urls=["https://example.gov/vf.zip"],
        visibility="private",
        parser_version="1.0.0",
        adapter_id="voter_roll",
    )
    r_priv = json.loads(priv_rec.read_text(encoding="utf-8"))
    assert r_priv["visibility"] == "private"
    assert r_priv["enclave_classification"] == ENCLAVE_CLASSIFICATION
    assert verify_parquet_receipt(priv_pq)["visibility"] == "private"

    # 5. Leak guard blocks private host paths and secrets in receipts
    bad_meta_url = "file://" + "/" + "Users/secret/file.csv"
    with pytest.raises(ValueError, match="Private path or secret leak"):
        stamp_parquet_receipt(
            ddb_pq,
            source_urls=[bad_meta_url],
        )


def test_overrides_loader_matching_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import r2_silver_intake.intake.overrides as overrides_mod

    monkeypatch.setattr(overrides_mod, "DEFAULT_OVERRIDES_PATH", tmp_path / "absent.json")
    assert load_intake_overrides() == ()
    with pytest.raises(FileNotFoundError):
        load_intake_overrides(tmp_path / "does_not_exist.json")

    ov_path = tmp_path / "overrides.json"
    ov_path.write_text(
        json.dumps(
            {
                "overrides": [
                    {
                        "match_glob": "raw/ny/*.txt",
                        "delimiter": ",",
                        "has_header": False,
                        "bad_rows_allowed": 0,
                        "reason": "NYC EDLevel headerless export",
                    },
                    {
                        "match_r2_key": "raw/ny/special.txt",
                        "format": "fixed_width",
                        "fixed_widths": [["id", 0, 5], ["val", 5, 10]],
                        "sheet_roles": {"Overview": "doc", "Data": "data"},
                        "json_record_path": ["results", "rows"],
                        "header_rows": [0, 1],
                        "skip_sheets": ["Notes"],
                        "reason": "Exact override beats glob",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded = load_intake_overrides(ov_path)
    exact = match_intake_override("raw/ny/special.txt", loaded)
    assert exact is not None and exact.format == "fixed_width"
    globbed = match_intake_override("raw/ny/other.txt", loaded)
    assert globbed is not None and globbed.has_header is False
    assert match_intake_override("raw/ca/other.csv", loaded) is None

    # Fail-closed validation cases
    for bad_entry in (
        {"match_r2_key": "a.csv", "reason": "   "},
        {"reason": "missing matcher"},
        {"match_r2_key": "a.csv", "reason": "ok", "bad_key": 1},
        {"match_r2_key": "a.csv", "reason": "ok", "bad_rows_allowed": True},
        {"match_r2_key": "a.csv", "reason": "ok", "sheet_roles": {"S1": "unknown"}},
        {"match_r2_key": "a.csv", "reason": "ok", "fixed_widths": [["x", 10, 5]]},
    ):
        bad_path = tmp_path / "bad.json"
        bad_path.write_text(json.dumps([bad_entry]), encoding="utf-8")
        with pytest.raises(ValueError):
            load_intake_overrides(bad_path)


def test_ddk_quality_deleted_and_unreferenced() -> None:
    tool_root = Path(__file__).resolve().parents[1]
    pkg_root = tool_root / "r2_silver_intake"
    assert not (pkg_root / "ddk_quality.py").exists()
    hits = [
        str(path.relative_to(tool_root))
        for path in sorted(pkg_root.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and "ddk_quality" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert hits == [], hits


def test_overrides_tab_space_delimiters_and_immutable_sheet_roles(tmp_path: Path) -> None:
    ov_path = tmp_path / "delim_overrides.json"
    ov_path.write_text(
        json.dumps(
            [
                {
                    "match_r2_key": "raw/tab.tsv",
                    "delimiter": "\t",
                    "sheet_roles": {"Data": "data"},
                    "reason": "Tab-delimited export",
                },
                {
                    "match_r2_key": "raw/space.txt",
                    "delimiter": " ",
                    "reason": "Space-delimited export",
                },
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_intake_overrides(ov_path)
    tab_ov = match_intake_override("raw/tab.tsv", loaded)
    space_ov = match_intake_override("raw/space.txt", loaded)
    assert tab_ov is not None and tab_ov.delimiter == "\t"
    assert space_ov is not None and space_ov.delimiter == " "
    assert tab_ov.sheet_roles is not None
    with pytest.raises(TypeError):
        tab_ov.sheet_roles["Injected"] = "doc"  # type: ignore[index]

    bad_empty = tmp_path / "empty_delim.json"
    bad_empty.write_text(
        json.dumps([{"match_r2_key": "raw/bad.txt", "delimiter": "", "reason": "Empty delim"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="delimiter"):
        load_intake_overrides(bad_empty)


def test_conformance_fails_closed_when_ddk_core_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    silver_root = tmp_path / "silver" / "v1"
    _write_clean_silver_tree(silver_root)
    real_import = importlib.import_module

    def fake_import(name: str, package: str | None = None) -> object:
        if name == "ddk.core":
            raise ImportError("simulated missing ddk.core")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    with pytest.raises(ImportError, match="simulated missing ddk.core"):
        run_silver_odcs_quality_gate(silver_root, engine="duckdb-python", families=["enr"])


def test_multifile_merged_column_types_and_case_collision_guard(tmp_path: Path) -> None:
    # 1. Compatible widening across files (int32 + int64) passes.
    compat_root = tmp_path / "compat" / "silver" / "v1"
    compat_enr = compat_root / "enr"
    compat_enr.mkdir(parents=True)
    t1 = pa.Table.from_pylist(
        [_sample_enr_row(choice_id="CH1", votes=10, vendor_total_votes=10)]
    ).cast(
        pa.schema(
            [
                pa.field(f.name, pa.int32()) if f.name == "votes" else f
                for f in ELECTION_RESULTS_ARROW_SCHEMA
            ]
        )
    )
    t2 = pa.Table.from_pylist(
        [_sample_enr_row(choice_id="CH2", votes=20, vendor_total_votes=20)],
        schema=ELECTION_RESULTS_ARROW_SCHEMA,
    )
    pq.write_table(t1, compat_enr / "part1.parquet")
    pq.write_table(t2, compat_enr / "part2.parquet")
    compat_receipt = run_silver_odcs_quality_gate(
        compat_root, engine="duckdb-python", families=["enr"]
    )
    assert compat_receipt["verdict"] == "PASS", compat_receipt["failures"]

    # 2. Incompatible type in second file (int64 vs string) fails closed.
    bad_type_root = tmp_path / "bad_type" / "silver" / "v1"
    bad_type_enr = bad_type_root / "enr"
    bad_type_enr.mkdir(parents=True)
    pq.write_table(t2, bad_type_enr / "part1.parquet")
    t_str_votes = pa.Table.from_pylist([_sample_enr_row(choice_id="CH3", votes="30")])
    pq.write_table(t_str_votes, bad_type_enr / "part2.parquet")
    with pytest.raises(ValueError, match="Incompatible Parquet schemas"):
        run_silver_odcs_quality_gate(bad_type_root, engine="duckdb-python", families=["enr"])

    # 3. Case-colliding columns across files (votes vs Votes) fail closed on DuckDB.
    case_root = tmp_path / "case_collision" / "silver" / "v1"
    case_enr = case_root / "enr"
    case_enr.mkdir(parents=True)
    pq.write_table(t2, case_enr / "part1.parquet")
    t_upper = t2.rename_columns(["Votes" if c == "votes" else c for c in t2.column_names])
    pq.write_table(t_upper, case_enr / "part2.parquet")
    with pytest.raises(ValueError, match="case-colliding column names"):
        run_silver_odcs_quality_gate(case_root, engine="duckdb-python", families=["enr"])


def test_write_silver_parquet_pyarrow_schema_and_large_string_parity(tmp_path: Path) -> None:
    raw_tbl = pa.table(
        {
            "state": pa.array(["DC", "VA"], type=pa.large_string()),
            "votes": pa.array([10, 20], type=pa.int32()),
        }
    )
    target_schema = pa.schema([("state", pa.string()), ("votes", pa.int64())])
    pq_path, _ = write_silver_parquet(
        raw_tbl,
        tmp_path / "cast_pa.parquet",
        expected_columns=["state", "votes"],
        arrow_schema=target_schema,
        source_urls=["https://example.gov/dc.csv"],
    )
    disk_schema = pq.read_schema(pq_path)
    assert disk_schema.field("state").type == pa.string()
    assert disk_schema.field("votes").type == pa.int64()

    # _write_pyarrow_table_atomic alone also normalizes large_string -> string.
    pq_direct, _ = write_parquet_with_receipt(
        pa.table({"state": pa.array(["MD"], type=pa.large_string())}),
        tmp_path / "direct_pa.parquet",
        source_urls=["https://example.gov/md.csv"],
        entity_grain="voter_aggregate",
        tier="C",
    )
    assert pq.read_schema(pq_direct).field("state").type == pa.string()


def test_stamp_pii_visibility_and_prewrite_no_orphan_parquet(tmp_path: Path) -> None:
    pii_pq = tmp_path / "existing_pii.parquet"
    pq.write_table(pa.table({"voter_id": ["V1"], "first_name": ["Alice"]}), pii_pq)
    with pytest.raises(ValueError, match="PII guard"):
        stamp_parquet_receipt(
            pii_pq,
            source_urls=["https://example.gov/vf.zip"],
            visibility="public",
        )
    _, priv_rec = stamp_parquet_receipt(
        pii_pq,
        source_urls=["https://example.gov/vf.zip"],
        visibility="private",
    )
    assert json.loads(priv_rec.read_text(encoding="utf-8"))["enclave_classification"] == (
        ENCLAVE_CLASSIFICATION
    )

    clean_df = pd.DataFrame({"state": ["DC"], "votes": [1]})
    contradict_pq = tmp_path / "contradict.parquet"
    with pytest.raises(ValueError, match="enclave_classification"):
        write_parquet_with_receipt(
            clean_df,
            contradict_pq,
            source_urls=["https://example.gov/dc.csv"],
            entity_grain="voter_aggregate",
            tier="C",
            visibility="public",
            enclave_classification=ENCLAVE_CLASSIFICATION,
        )
    assert not contradict_pq.exists()

    bad_cons_pq = tmp_path / "bad_cons.parquet"
    with pytest.raises(ValueError, match="conservation.silver_rows"):
        write_parquet_with_receipt(
            clean_df,
            bad_cons_pq,
            source_urls=["https://example.gov/dc.csv"],
            entity_grain="voter_aggregate",
            tier="C",
            conservation={"silver_rows": 999},
        )
    assert not bad_cons_pq.exists()

    leak_pq = tmp_path / "leak.parquet"
    bad_url = "file://" + "/" + "Users/secret/file.csv"
    with pytest.raises(ValueError, match="Private path or secret leak"):
        write_parquet_with_receipt(
            clean_df,
            leak_pq,
            source_urls=[bad_url],
            entity_grain="voter_aggregate",
            tier="C",
        )
    assert not leak_pq.exists()


def test_require_all_families_fails_when_pdf_tables_target_missing(tmp_path: Path) -> None:
    silver_root = tmp_path / "silver" / "v1"
    write_silver_parquet(
        pd.DataFrame([_sample_pdf_summary_row()]),
        silver_root / "pdf_reports" / "pdf_summary_only.parquet",
        expected_columns=PDF_DOCUMENT_SUMMARY_COLUMNS,
        arrow_schema=PDF_DOCUMENT_SUMMARY_ARROW_SCHEMA,
        source_urls=["https://example.gov/audit.pdf"],
    )
    receipt = run_silver_odcs_quality_gate(
        silver_root,
        engine="duckdb-python",
        families=["pdf_reports"],
        require_all_families=True,
    )
    assert receipt["verdict"] == "FAIL"
    assert receipt["families"]["pdf_reports"]["verdict"] == "FAIL"
    assert (
        receipt["families"]["pdf_reports"]["tables"]["silver_pdf_table_rows"]["verdict"] == "FAIL"
    )
    assert any(
        f["check_id"] == "silver_pdf_table_rows:missing-parquet-files" for f in receipt["failures"]
    )


def test_gate_cli_out_receipt_leak_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import r2_silver_intake.intake.silver_odcs_gate as gate_mod

    leaked = "/" + "Users/alice/secret.parquet"
    monkeypatch.setattr(
        gate_mod,
        "run_silver_odcs_quality_gate",
        lambda *args, **kwargs: {
            "verdict": "PASS",
            "engine": "duckdb-python",
            "targets_checked": 1,
            "passed_rule_count": 1,
            "total_rule_count": 1,
            "failed_rule_count": 0,
            "unmapped_rule_count": 0,
            "failures": [],
            "leaked_path": leaked,
        },
    )
    out_path = tmp_path / "gate_receipt.json"
    with pytest.raises(ValueError, match="Private path or secret leak"):
        gate_main(["--silver-root", str(tmp_path), "--out", str(out_path)])
    assert not out_path.exists()
