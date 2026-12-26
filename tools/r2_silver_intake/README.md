# r2_silver_intake

Self-contained raw-to-Silver intake, quality gating, blind audit, and R2 archive reconciliation toolkit for the private `dad-spicygov-raw` election archive.

## What it does

- **Schema probe, quarantine oracle & 2-ring PII policy** (`r2_silver_intake/intake/`): Probes raw archive objects without leaking private paths or PII, detects mislabeled mirror files, centralizes pure-PII 2-ring routing (`pii_policy.py` with `--allow-license-restricted-zero-pii` across the intake CLIs), separates `silver/v1/` public-safe from `silver_private/v1/` private enclave outputs, and normalizes CVR, ENR, GeoJSON, Excel, tabular, archive, chunked, and PDF/OCR inputs into ZSTD Parquet tables with `silver_receipt.v2` SHA-256 receipts, excluded-input freshness parity, and atomic per-archive completion manifests.
- **Wave 5 structured JSON, rescues & Ring-0 promotion** (`normalize_r2_json_and_rescues.py`, `promote_h1_ring0.py`): `normalize_r2_json_and_rescues.py` handles structured JSON, Esri ArcGIS, Tally, and VT ENR normalization alongside audited false-positive tabular/GIS rescues. `promote_h1_ring0.py` provides `promote-enclave` zero-reparse Ring-0 promotion from `silver_private_catalog.v1.json` and `index-pre-normalized` registration for already-normalized Parquets.
- **DRY ODCS v3.2.0 SQL quality gate** (`r2_silver_intake/intake/silver_odcs_gate.py` + `contracts/*.odcs.json`): Evaluates the 5 canonical Silver Parquet families (`enr`, `cvr_canonical`, `geojson`, `pdf_reports`, `derived`) directly against shared ODCS v3.2.0 contracts via Data Design Kit (`ddk.odcs_sql_runner`) and DuckDB.
- **Gate 2 blind auditor** (`r2_silver_intake/cli/audit_silver_outputs.py`): Audits Silver Parquets in parallel via footer metadata and head-row peeks across visibility/PII isolation, header/banner integrity, CVR metadata & value hygiene, JSON blobs, `tabular_extreme_wide_singleton` detection, truncation cliffs, geo consistency, cluster fragmentation, null masking, default-enabled `--require-documented-provenance` enforcement, and Gate 6 `derived` disclosure control (`asserted=false`, `k >= 11` small-cell scan) before any R2 publish.
- **Fail-closed atomic publisher, reconciler & invalid-data ledger** (`publish_silver_release.py`, `reconcile_raw_archive.py`, `build_raw_invalid_inventory.py`): Shards oversized Parquets under the R2 single-PUT bound, verifies receipt SHA-256/MD5 checksums, uploads and prunes orphans concurrently under rate-limit pacing, supports `--merge-live` catalog and cluster-index carry-forward (including when `--no-auto-rebuild-indexes` is set) with detached monotonic release seals (`manifests/seals/`), reconciles `manifests/raw_archive_manifest.v1.json` against live R2 with zero drift, and compiles unified provenance and raw-invalidity coverage across public, private, and pre-normalized tiers.
- **Apple Silicon `fast-ocr` PDF normalization** (`normalize_r2_pdf_ocr.py`, `normalize_r2_archive_pdfs_ocr.py`): Runs local `fast-ocr` (with Tesseract fallback) across standalone, archive-embedded, chunked, and private-enclave PDFs with batch checkpointing (`--resume`).

## Usage

Run all commands from `tools/r2_silver_intake/`:

```sh
uv sync
uv run python -m r2_silver_intake.cli.probe_r2_archive --help
uv run python -m r2_silver_intake.cli.mirror_intake_oracle --help
uv run python -m r2_silver_intake.cli.normalize_r2_silver --help
uv run python -m r2_silver_intake.cli.normalize_r2_json_and_rescues --help
uv run python -m r2_silver_intake.cli.normalize_r2_archives --help
uv run python -m r2_silver_intake.cli.normalize_r2_chunked --help
uv run python -m r2_silver_intake.cli.normalize_r2_private_enclave --help
uv run python -m r2_silver_intake.cli.normalize_r2_pdf_ocr --help
uv run python -m r2_silver_intake.cli.normalize_r2_archive_pdfs_ocr --help
uv run python -m r2_silver_intake.cli.promote_h1_ring0 --help
uv run python -m r2_silver_intake.intake.silver_odcs_gate --help
uv run python -m r2_silver_intake.cli.audit_silver_outputs --help
uv run python -m r2_silver_intake.cli.publish_silver_release --help
uv run python -m r2_silver_intake.cli.reconcile_raw_archive --help
uv run python -m r2_silver_intake.cli.build_raw_invalid_inventory --help
```

## Tests & lint

```sh
uv run ruff check .
uv run ruff format --check .
EAVS_REQUIRE_DDK_QUALITY=1 uv run pytest
```
