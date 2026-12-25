# r2_silver_intake

Self-contained raw-to-Silver intake, quality gating, blind audit, and R2 archive reconciliation toolkit for the private `dad-spicygov-raw` election archive.

## What it does

- **Schema probe & quarantine oracle** (`r2_silver_intake/intake/`): Probes raw archive objects without leaking private paths or PII, detects mislabeled mirror files, enforces entity-grain PII separation (`silver/v1/` public-safe vs. `silver_private/v1/` private enclave), and normalizes CVR, ENR, GeoJSON, Excel, tabular, archive, chunked, and PDF/OCR inputs into ZSTD Parquet tables with SHA-256 receipts.
- **DRY ODCS v3.2.0 SQL quality gate** (`r2_silver_intake/intake/silver_odcs_gate.py` + `contracts/*.odcs.json`): Evaluates canonical Silver Parquet families directly against shared ODCS v3.2.0 contracts via Data Design Kit (`ddk.odcs_sql_counters`) and DuckDB.
- **6-gate deterministic blind audit** (`r2_silver_intake/cli/audit_silver_outputs.py`): Exhaustively streams PyArrow row groups to verify zero quarantine/PII/path leaks, cross-state CVR attribution, ENR vote-type conservation, header integrity, and stratified sampling before any R2 publish.
- **Fail-closed atomic publisher & reconciler** (`publish_silver_release.py`, `reconcile_raw_archive.py`, `build_raw_invalid_inventory.py`): Shards oversized Parquets under the R2 single-PUT bound, verifies receipt SHA-256/MD5 checksums, uploads idempotently, runs live ETag/SHA-256 readbacks, and reconciles `manifests/raw_archive_manifest.v1.json` against live R2 with zero drift.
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
