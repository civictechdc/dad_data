# r2_silver_intake

Self-contained raw-to-Silver intake, quality gating, blind audit, and R2 archive reconciliation toolkit for the private `dad-spicygov-raw` election archive.

## What it does

- **Schema probe, quarantine oracle & 2-ring PII policy** (`r2_silver_intake/intake/`): Probes raw archive objects without leaking private paths or PII, detects mislabeled mirror files, centralizes pure-PII 2-ring routing (`pii_policy.py` with `--allow-license-restricted-zero-pii` across all 5 intake CLIs), separates `silver/v1/` public-safe from `silver_private/v1/` private enclave outputs, and normalizes CVR, ENR, GeoJSON, Excel, tabular, archive, chunked, and PDF/OCR inputs into ZSTD Parquet tables with `silver_receipt.v2` SHA-256 receipts, excluded-input freshness parity, and atomic per-archive completion manifests.
- **DRY ODCS v3.2.0 SQL quality gate** (`r2_silver_intake/intake/silver_odcs_gate.py` + `contracts/*.odcs.json`): Evaluates all 5 canonical Silver Parquet families (`enr`, `cvr_canonical`, `geojson`, `pdf_reports`, `derived`) directly against shared ODCS v3.2.0 contracts via Data Design Kit (`ddk.odcs_sql_runner`) and DuckDB.
- **8-rule DRY universal detector** (`r2_silver_intake/cli/audit_silver_outputs.py`): Audits Silver Parquets in parallel via footer metadata + head-row peeks across visibility/PII isolation, header/banner integrity, CVR metadata & value hygiene, JSON blobs, truncation cliffs, geo consistency, cluster fragmentation, null masking, and Gate 6 `derived` disclosure control (`asserted=false`, `k >= 11` small-cell scan) before any R2 publish.
- **Fail-closed atomic publisher & reconciler** (`publish_silver_release.py`, `reconcile_raw_archive.py`, `build_raw_invalid_inventory.py`): Shards oversized Parquets under the R2 single-PUT bound, verifies receipt SHA-256/MD5 checksums, uploads and prunes orphans concurrently under rate-limit pacing, supports `--merge-live` catalog/cluster-index carry-forward with detached monotonic release seals (`manifests/seals/`), runs live ETag/SHA-256 readbacks, and reconciles `manifests/raw_archive_manifest.v1.json` against live R2 with zero drift.
- **Apple Silicon `fast-ocr` PDF normalization** (`normalize_r2_pdf_ocr.py`, `normalize_r2_archive_pdfs_ocr.py`): Runs local `fast-ocr` (with Tesseract fallback) across standalone, archive-embedded, chunked, and private-enclave PDFs with batch checkpointing (`--resume`).

## Usage

Run all commands from `tools/r2_silver_intake/`:

```sh
uv sync
uv run python -m r2_silver_intake.intake.silver_odcs_gate --help
uv run python -m r2_silver_intake.cli.audit_silver_outputs --help
uv run python -m r2_silver_intake.cli.publish_silver_release --help
uv run python -m r2_silver_intake.cli.reconcile_raw_archive --help
```

## Tests & lint

```sh
uv run ruff check .
uv run ruff format --check .
EAVS_REQUIRE_DDK_QUALITY=1 uv run pytest
```
