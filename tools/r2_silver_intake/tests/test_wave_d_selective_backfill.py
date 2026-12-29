"""Unit tests and planted negative controls for wave_d_selective_backfill.py."""

from __future__ import annotations

import io
import json
from pathlib import Path
import shutil
import tarfile
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import pytest

from r2_silver_intake.cli import R2Client
from r2_silver_intake.cli.wave_d_selective_backfill import (
    DEFAULT_WAVE_D_GROUPS,
    ReadOnlyR2Client,
    RunnerKind,
    WaveDTargetGroup,
    _default_cli_runner,
    resolve_baseline_silver_keys,
    run_wave_d_backfill,
    slice_schema_catalog,
)
from r2_silver_intake.intake.adapters import CVR_CANONICAL_ARROW_SCHEMA, CVR_CANONICAL_COLUMNS
from r2_silver_intake.intake.pii_policy import PRIVATE_RESTRICTED_LICENSE
from r2_silver_intake.intake.writers import write_silver_parquet


class _FakeR2Store:
    """In-memory read-only R2 fake serving staged local bytes by key."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self._objects = dict(objects)
        self.downloaded_keys: list[str] = []

    def download_to_file(
        self,
        key: str,
        dest_path: Path,
        *,
        expected_size: int | None = None,
        expected_etag: str | None = None,
    ) -> None:
        if key not in self._objects:
            raise FileNotFoundError(f"Fake R2 missing key {key!r}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self._objects[key])
        self.downloaded_keys.append(key)


def _catalog_row(
    r2_key: str,
    *,
    route: str = "tabular",
    source_group: str = "test_group",
    license_class: str = "open_academic_civic",
    header_sig: str = "abc123",
) -> dict[str, Any]:
    return {
        "r2_key": r2_key,
        "sha256": "a" * 64,
        "source_group": source_group,
        "license_class": license_class,
        "route": route,
        "header_sig": header_sig,
        "declared_ext": Path(r2_key).suffix,
        "detected_format": "csv",
        "stored_bytes": 128,
    }


def _make_hart_jbc_tar_bytes() -> bytes:
    """Build a tiny valid Hart TX Crystal-Reports JBC CSV .tar.gz for montgomery recovery."""
    csv_body = "\r\n".join(
        [
            '"March 1 Primary Election ED JBC","Votes by Precinct"',
            '"Contest Title","Candidate/Option"',
            '"President || D","Candidate A","","9/8/2022  9:36:46AM","Page -1 of 1"',
            '"President || R","Candidate B","","9/8/2022  9:36:46AM","Page -1 of 1"',
        ]
    ).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="montgomery_2020_jbc.csv")
        info.size = len(csv_body)
        tf.addfile(info, io.BytesIO(csv_body))
    return buf.getvalue()


def _write_cvr_fixture(path: Path, *, r2_key: str, votes: int = 100) -> Path:
    df = pd.DataFrame(
        [
            {
                "vendor_format": "dominion_csv_4row",
                "source_r2_key": r2_key,
                "source_sha256": "b" * 64,
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "San Joaquin County",
                "election_label": "2024 General",
                "precinct_name": "P001",
                "ballot_type": "Election Day",
                "contest_name": "President",
                "selection_name": "Candidate A",
                "party": "DEM",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": votes,
            }
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    pq_path, _ = write_silver_parquet(
        df,
        path,
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=[f"r2://dad-spicygov-raw/{r2_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={r2_key: "b" * 64},
        visibility="public",
        parser_version="cvr_canonical@2.0.0",
        adapter_id="cvr_canonical",
        silver_r2_key=f"silver/v1/cvr_canonical/{path.name}",
        conservation={"raw_rows": 1, "silver_rows": 1, "bad_rows": 0},
    )
    return pq_path


def test_read_only_r2_client_blocks_every_mutation_method() -> None:
    """Planted negative control: ReadOnlyR2Client must refuse all R2 writes and deletes."""
    ro = ReadOnlyR2Client(R2Client(token="dummy-offline-token"))
    with pytest.raises(PermissionError, match="put_bytes"):
        ro.put_bytes("silver/v1/test.parquet", b"x")
    with pytest.raises(PermissionError, match="put_file"):
        ro.put_file("silver/v1/test.parquet", Path("unused"))
    with pytest.raises(PermissionError, match="put_json"):
        ro.put_json("manifests/silver_catalog.v1.json", {})
    with pytest.raises(PermissionError, match="delete_object"):
        ro.delete_object("raw/dup.zip")


def test_slice_schema_catalog_expands_va_closure_and_quarantines_glenn_and_enclave() -> None:
    """Slicer isolates targeted keys, expands VA closure, quarantines glenn, and holds Ring-1."""
    glenn_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"
    mont_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz"
    va_xml = "raw/fetched-tier-bc/votedatabase_cvr_mirror/va/spotsylvania_cvr_1.xml.gz"
    va_csv = "raw/fetched-tier-bc/votedatabase_cvr_mirror/va/fairfax_cvr.csv.gz"
    priv_key = "raw/fetched-tier-bc/tier1_pa/mail_ballots/pa_voters_2024.csv"
    unrelated_key = "raw/fetched-tier-bc/unrelated/huge_corpus_file.csv.gz"

    df = pd.DataFrame(
        [
            _catalog_row(glenn_key, route="cvr_canonical", source_group="votedatabase_cvr_mirror"),
            _catalog_row(
                mont_key, route="cvr_canonical", source_group="votedatabase_cvr_mirror/tx"
            ),
            _catalog_row(va_xml, route="cvr_canonical", source_group="votedatabase_cvr_mirror/va"),
            _catalog_row(va_csv, route="cvr_canonical", source_group="votedatabase_cvr_mirror/va"),
            _catalog_row(
                priv_key,
                route="quarantine_pii_restricted",
                license_class=PRIVATE_RESTRICTED_LICENSE,
            ),
            _catalog_row(unrelated_key, route="tabular", source_group="unrelated"),
        ]
    )
    selected = tuple(
        g
        for g in DEFAULT_WAVE_D_GROUPS
        if g.group_id in ("hart_nist_xml_cvr", "recoverable_tar_cvr")
    )
    plan = slice_schema_catalog(df, groups=selected, extra_raw_keys=(priv_key,))

    assert plan.missing_keys == ()
    assert plan.runnable_by_runner["silver_cvr"] == (va_csv, va_xml)
    assert plan.runnable_by_runner["tar_cvr_recovery"] == (mont_key,)
    assert glenn_key in plan.quarantined_keys
    assert "oracle_inner_duplicate" in plan.quarantined_keys[glenn_key]
    assert priv_key in plan.private_enclave_keys
    assert unrelated_key not in set(plan.sliced_df["r2_key"])
    assert glenn_key not in set(plan.sliced_df["r2_key"])
    assert priv_key not in set(plan.sliced_df["r2_key"])


def test_run_wave_d_backfill_exact_match_plus_recovered_tar_passes_audit_and_odcs(
    tmp_path: Path,
) -> None:
    """End-to-end offline backfill passes --baseline-dir replay diff, ODCS gate, and leak guard."""
    sj_key = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip"
    mont_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/tx/montgomery__2015_2022_csvs.tar.gz"
    glenn_key = "raw/fetched-tier-bc/votedatabase_cvr_mirror/ca/2024_glenn_json_bundle.tar.gz"
    base_silver_key = "silver/v1/cvr_canonical/arch_cvr_ca_sanjoaquin_2024.parquet"

    # Build synthetic baseline Parquet bytes in memory for _FakeR2Store.
    seed_dir = tmp_path / "seed"
    seed_pq = _write_cvr_fixture(seed_dir / "arch_cvr_ca_sanjoaquin_2024.parquet", r2_key=sj_key)
    seed_rec = Path(str(seed_pq) + ".sha256.json")

    catalog_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame(
        [
            _catalog_row(sj_key, route="unmapped", source_group="tier4_serp_ca"),
            _catalog_row(
                mont_key, route="cvr_canonical", source_group="votedatabase_cvr_mirror/tx"
            ),
            _catalog_row(glenn_key, route="cvr_canonical", source_group="votedatabase_cvr_mirror"),
        ]
    ).to_parquet(catalog_path, index=False)

    lineage_path = tmp_path / "silver_lineage.v1.json"
    lineage_doc = {"entries": {base_silver_key: {"raw_r2_keys": [sj_key]}}}
    lineage_path.write_text(json.dumps(lineage_doc), encoding="utf-8")
    assert resolve_baseline_silver_keys(lineage_doc, [sj_key]) == (base_silver_key,)

    fake_r2 = _FakeR2Store(
        {
            base_silver_key: seed_pq.read_bytes(),
            mont_key: _make_hart_jbc_tar_bytes(),
        }
    )

    def _fake_runner(runner: RunnerKind, argv: list[str]) -> int:
        assert "--upload" not in argv
        stage = Path(argv[argv.index("--stage-dir") + 1])
        dest_pq = stage / base_silver_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(seed_pq, dest_pq)
        shutil.copy2(seed_rec, Path(str(dest_pq) + ".sha256.json"))
        # Plant a partial _cluster_index.parquet to verify automatic pruning before replay diff.
        idx_dir = stage / "silver" / "v1" / "tabular"
        idx_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{"cluster": "slice"}]).to_parquet(idx_dir / "_tabular_cluster_index.parquet")
        return 0

    groups = (
        WaveDTargetGroup(
            group_id="test_sj",
            description="San Joaquin fixture",
            runner="archives",
            raw_keys=(sj_key,),
        ),
        WaveDTargetGroup(
            group_id="test_tar",
            description="Glenn + Montgomery fixtures",
            runner="tar_cvr_recovery",
            raw_keys=(glenn_key, mont_key),
        ),
    )
    work_dir = tmp_path / "work"
    receipt = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=work_dir,
        r2_store=fake_r2,
        groups=groups,
        cli_runner=_fake_runner,
    )

    assert receipt["live_r2_mutations"] == 0
    assert receipt["summary"]["verdict"] == "PASS"
    assert receipt["summary"]["audit_verdict"] == "PASS"
    assert receipt["summary"]["regression_count"] == 0
    assert receipt["summary"]["pii_failure_count"] == 0
    assert receipt["summary"]["odcs_verdict"] == "PASS"
    assert receipt["summary"]["exact_match_tables"] == 1
    assert receipt["summary"]["added_recovered_tables"] == 1
    assert receipt["pruned_partial_cluster_indices"] == ["tabular/_tabular_cluster_index.parquet"]
    assert glenn_key in receipt["quarantined_keys"]

    # Confirm receipt file on disk is leak-free and contains zero host paths.
    receipt_text = (work_dir / "replay_diff_receipt.json").read_text(encoding="utf-8")
    assert "/" + "Users" + "/" not in receipt_text
    assert "~" + "/" not in receipt_text


def test_run_wave_d_backfill_fails_closed_on_planted_row_regression(tmp_path: Path) -> None:
    """Planted negative control: candidate with fewer rows than baseline must FAIL replay diff."""
    sj_key = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip"
    base_silver_key = "silver/v1/cvr_canonical/arch_cvr_ca_sanjoaquin_2024.parquet"

    # Baseline has 2 rows; candidate drops to 1 row -> regression!
    seed_dir = tmp_path / "seed"
    base_df = pd.DataFrame(
        [
            {
                "vendor_format": "dominion_csv_4row",
                "source_r2_key": sj_key,
                "source_sha256": "b" * 64,
                "source_trust": "unverified_third_party_mirror",
                "reconciled_vs_official": False,
                "jurisdiction_name": "San Joaquin County",
                "election_label": "2024 General",
                "precinct_name": f"P00{i}",
                "ballot_type": "Election Day",
                "contest_name": "President",
                "selection_name": f"Candidate {i}",
                "party": "DEM",
                "is_overvote": False,
                "is_undervote": False,
                "is_writein": False,
                "votes": 100,
            }
            for i in (1, 2)
        ],
        columns=list(CVR_CANONICAL_COLUMNS),
    )
    base_pq, _ = write_silver_parquet(
        base_df,
        seed_dir / "base.parquet",
        expected_columns=CVR_CANONICAL_COLUMNS,
        arrow_schema=CVR_CANONICAL_ARROW_SCHEMA,
        source_urls=[f"r2://dad-spicygov-raw/{sj_key}"],
        entity_grain="voter_aggregate",
        raw_sha256={sj_key: "b" * 64},
        visibility="public",
        parser_version="cvr_canonical@2.0.0",
        adapter_id="cvr_canonical",
        silver_r2_key=base_silver_key,
        conservation={"raw_rows": 2, "silver_rows": 2, "bad_rows": 0},
    )
    cand_pq = _write_cvr_fixture(seed_dir / "cand.parquet", r2_key=sj_key)
    cand_rec = Path(str(cand_pq) + ".sha256.json")

    catalog_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame([_catalog_row(sj_key, route="unmapped", source_group="tier4_serp_ca")]).to_parquet(
        catalog_path, index=False
    )
    lineage_path = tmp_path / "silver_lineage.v1.json"
    lineage_path.write_text(
        json.dumps({"entries": {base_silver_key: {"raw_r2_keys": [sj_key]}}}),
        encoding="utf-8",
    )
    fake_r2 = _FakeR2Store({base_silver_key: base_pq.read_bytes()})

    def _regressed_runner(runner: RunnerKind, argv: list[str]) -> int:
        stage = Path(argv[argv.index("--stage-dir") + 1])
        dest_pq = stage / base_silver_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cand_pq, dest_pq)
        shutil.copy2(cand_rec, Path(str(dest_pq) + ".sha256.json"))
        return 0

    receipt = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=tmp_path / "work",
        r2_store=fake_r2,
        groups=(
            WaveDTargetGroup(
                group_id="test_reg",
                description="Regression control",
                runner="archives",
                raw_keys=(sj_key,),
            ),
        ),
        cli_runner=_regressed_runner,
    )
    assert receipt["summary"]["verdict"] == "FAIL"
    assert receipt["summary"]["regression_count"] == 1
    assert receipt["audit_silver_outputs"]["replay_diff"]["verdict"] == "FAIL"
    assert pq.read_metadata(tmp_path / "work" / "candidate" / base_silver_key).num_rows == 1


def test_run_wave_d_backfill_fails_closed_on_planted_odcs_violation(tmp_path: Path) -> None:
    """Planted negative control: candidate with votes=0 must fail the Silver ODCS gate."""
    sj_key = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip"
    base_silver_key = "silver/v1/cvr_canonical/arch_cvr_ca_sanjoaquin_2024.parquet"
    seed_dir = tmp_path / "seed"
    bad_pq = _write_cvr_fixture(
        seed_dir / "arch_cvr_ca_sanjoaquin_2024.parquet", r2_key=sj_key, votes=0
    )
    bad_rec = Path(str(bad_pq) + ".sha256.json")

    catalog_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame([_catalog_row(sj_key, route="unmapped", source_group="tier4_serp_ca")]).to_parquet(
        catalog_path, index=False
    )
    lineage_path = tmp_path / "silver_lineage.v1.json"
    lineage_path.write_text(json.dumps({"entries": {}}), encoding="utf-8")

    def _bad_runner(runner: RunnerKind, argv: list[str]) -> int:
        stage = Path(argv[argv.index("--stage-dir") + 1])
        dest_pq = stage / base_silver_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bad_pq, dest_pq)
        shutil.copy2(bad_rec, Path(str(dest_pq) + ".sha256.json"))
        return 0

    receipt = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=tmp_path / "work",
        r2_store=_FakeR2Store({}),
        groups=(
            WaveDTargetGroup(
                group_id="test_odcs",
                description="ODCS negative control",
                runner="archives",
                raw_keys=(sj_key,),
            ),
        ),
        cli_runner=_bad_runner,
    )
    assert receipt["summary"]["verdict"] == "FAIL"
    assert receipt["summary"]["odcs_verdict"] == "FAIL"
    assert any(f["check_id"] == "cvr-votes-positive" for f in receipt["odcs_gate"]["failures"])


def test_run_wave_d_backfill_distinguishes_retagged_signature_from_missing_raw_key(
    tmp_path: Path,
) -> None:
    """Same source_r2_key under a new cluster hash is retagged; missing raw key fails closed."""
    sj_key = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip"
    old_key = "silver/v1/cvr_canonical/arch_cvr_old_sig.parquet"
    new_key = "silver/v1/cvr_canonical/arch_cvr_new_sig.parquet"

    seed_dir = tmp_path / "seed"
    base_pq = _write_cvr_fixture(seed_dir / "arch_cvr_old_sig.parquet", r2_key=sj_key)
    new_pq = _write_cvr_fixture(seed_dir / "arch_cvr_new_sig.parquet", r2_key=sj_key)
    new_rec = Path(str(new_pq) + ".sha256.json")

    catalog_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame([_catalog_row(sj_key, route="unmapped", source_group="tier4_serp_ca")]).to_parquet(
        catalog_path, index=False
    )
    lineage_path = tmp_path / "silver_lineage.v1.json"
    lineage_path.write_text(
        json.dumps({"entries": {old_key: {"raw_r2_keys": [sj_key]}}}),
        encoding="utf-8",
    )

    def _retag_runner(runner: RunnerKind, argv: list[str]) -> int:
        assert "--only-stale" in argv
        stage = Path(argv[argv.index("--stage-dir") + 1])
        dest_pq = stage / new_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(new_pq, dest_pq)
        shutil.copy2(new_rec, Path(str(dest_pq) + ".sha256.json"))
        return 0

    receipt = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=tmp_path / "work_retag",
        r2_store=_FakeR2Store({old_key: base_pq.read_bytes()}),
        groups=(
            WaveDTargetGroup(
                group_id="test_retag",
                description="Retagged signature check",
                runner="archives",
                raw_keys=(sj_key,),
            ),
        ),
        only_stale=True,
        cli_runner=_retag_runner,
    )
    assert receipt["summary"]["verdict"] == "PASS"
    assert receipt["summary"]["regression_count"] == 0
    assert receipt["summary"]["retagged_signature_tables"] == 1
    assert receipt["baseline_raw_keys_missing"] == []

    # Planted negative control: runner emits nothing -> baseline raw key truly missing -> FAIL.
    def _drop_runner(runner: RunnerKind, argv: list[str]) -> int:
        return 0

    dropped = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=tmp_path / "work_drop",
        r2_store=_FakeR2Store({old_key: base_pq.read_bytes()}),
        groups=(
            WaveDTargetGroup(
                group_id="test_drop",
                description="Dropped key negative control",
                runner="archives",
                raw_keys=(sj_key,),
            ),
        ),
        cli_runner=_drop_runner,
    )
    assert dropped["summary"]["verdict"] == "FAIL"
    assert dropped["summary"]["regression_count"] == 1
    assert dropped["baseline_raw_keys_missing"] == [sj_key]


def test_default_cli_runner_rejects_upload_flag_and_comparison_errors_fail_verdict(
    tmp_path: Path,
) -> None:
    """Planted negative controls: --upload raises PermissionError; comparison_errors fails PASS."""
    with pytest.raises(PermissionError, match="forbids --upload"):
        _default_cli_runner("silver_cvr", ["--schema-catalog", "x.parquet", "--upload"])

    sj_key = "raw/fetched-tier-bc/tier4_serp_ca/cvr_mirror/ca_sanjoaquin_2024_cvr.zip"
    base_silver_key = "silver/v1/cvr_canonical/arch_cvr_ca_sanjoaquin_2024.parquet"
    seed_dir = tmp_path / "seed"
    seed_pq = _write_cvr_fixture(seed_dir / "arch_cvr_ca_sanjoaquin_2024.parquet", r2_key=sj_key)
    seed_rec = Path(str(seed_pq) + ".sha256.json")

    catalog_path = tmp_path / "schema_catalog.parquet"
    pd.DataFrame([_catalog_row(sj_key, route="unmapped", source_group="tier4_serp_ca")]).to_parquet(
        catalog_path, index=False
    )
    lineage_path = tmp_path / "silver_lineage.v1.json"
    lineage_path.write_text(
        json.dumps({"entries": {base_silver_key: {"raw_r2_keys": [sj_key]}}}),
        encoding="utf-8",
    )

    def _copy_runner(runner: RunnerKind, argv: list[str]) -> int:
        stage = Path(argv[argv.index("--stage-dir") + 1])
        dest_pq = stage / base_silver_key
        dest_pq.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(seed_pq, dest_pq)
        shutil.copy2(seed_rec, Path(str(dest_pq) + ".sha256.json"))
        return 0

    def _audit_with_comparison_error(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "verdict": "FAIL",
            "parquets_audited": 1,
            "p0_failure_count": 1,
            "p0_failures": [{"gate": "replay_diff", "reason": "table_comparison_failed"}],
            "p1_warning_count": 0,
            "p1_warning_counts_by_gate": {},
            "family_stats": {},
            "replay_diff": {
                "verdict": "FAIL",
                "tables_compared": 0,
                "missing_tables": [],
                "added_tables": [],
                "comparison_errors": {
                    "cvr_canonical/arch_cvr_ca_sanjoaquin_2024.parquet": "IOError"
                },
                "tables": {},
            },
        }

    receipt = run_wave_d_backfill(
        schema_catalog_path=catalog_path,
        lineage_path=lineage_path,
        work_dir=tmp_path / "work_cmp_err",
        r2_store=_FakeR2Store({base_silver_key: seed_pq.read_bytes()}),
        groups=(
            WaveDTargetGroup(
                group_id="test_cmp_err",
                description="Comparison error negative control",
                runner="archives",
                raw_keys=(sj_key,),
            ),
        ),
        cli_runner=_copy_runner,
        audit_fn=_audit_with_comparison_error,
    )
    assert receipt["summary"]["verdict"] == "FAIL"
    assert receipt["summary"]["regression_count"] == 0
    assert receipt["summary"]["odcs_verdict"] == "PASS"
