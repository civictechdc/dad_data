# r2_silver_intake

Self-contained raw-to-Silver intake, quality gating, blind audit, and R2 archive reconciliation toolkit for the private `dad-spicygov-raw` election archive.

## What it does

- **Schema probe, quarantine oracle & 2-ring PII policy** (`r2_silver_intake/intake/`): Probes raw archive objects without leaking private paths or PII using ZIP Local File Header (LFH) prefix sniffing and `.rds`/`.rda`/`.rdata` R-binary exclusion (`schema_probe.py`, `registry.py`), detects mislabeled mirror files and quarantines opaque-UUID ENR payloads (`OPAQUE_UUID_ENR` in `oracle.py`, `registry.py`, and `audit_silver_outputs.py`), centralizes pure-PII 2-ring routing (`pii_policy.py` with `--allow-license-restricted-zero-pii` and exact dataset-key + explicit column allowlists with runtime payload checks), and normalizes CVR (Allegheny/repeated-header, Civera GraphQL, plus shared manifest/config sidecar and non-CVR election-summary/SSRS header guards `_is_cvr_manifest_or_config_member`, `_is_non_cvr_summary_member`, and `cvr_canonical.py` Rule 17 across `parse_cvr_zip`, `parse_rcv_tar_xz`, and `_parse_private_cvr_zip`), ENR (including Clarity SpreadsheetML `MergeAcross` / bounded `Index` expansion, blank-col0 subheaders, and worksheet `contest_id` identity in `archive_unpacker.py`), GeoJSON (DuckDB Spatial layered CTE `TRY(ST_MakeValid)` geometry repair plus `.kml`/`.kml.gz` and `detailxml.zip` DTD/XXE guards), Excel, tabular (SC `EV-Totals` `row_grain` conservation), archive, chunked, and PDF/OCR inputs into ZSTD Parquet tables with `silver_receipt.v2` SHA-256 receipts, excluded-input freshness parity, and atomic per-archive completion manifests.
- **Disjoint Silver, Archive & H1 enclave runners** (`normalize_r2_silver.py`, `normalize_r2_archives.py`, `normalize_r2_chunked.py`, `normalize_r2_private_enclave.py`, `normalize_r2_json_and_rescues.py`, `promote_h1_ring0.py`): Enforces 1:1 disjoint single-owner routing (`normalize_r2_silver.py` owns `sqlite`, `.kml.gz`, `.NET` DataSet XML, Stata `.dta`, `tally_enr_json`, and structured CVR tars; `normalize_r2_archives.py` owns `zip`, `zip_gz`, `el155_tar`, `clarity_tar`, `oe_tar`, and Census VRA `Sec203` encoding-aware DuckDB streaming), normalizes empty/whitespace strings to `NULL` across chunked/enclave/streaming CSV paths, enforces `assert_r2_keys_group_closure` on selective replays across all five intake runners, promotes zero-reparse Ring-0 enclave tables via `promote_h1_ring0.py` with `--repair-reparse` and `--canonical-headers` (FL-19 / NYC-22 / CRS `ST_Transform` / subtotal stripping), and handles structured JSON, Esri ArcGIS, Tally, and VT ENR normalization alongside audited false-positive rescues.
- **DRY ODCS v3.2.0 SQL quality gate** (`r2_silver_intake/intake/silver_odcs_gate.py` + `contracts/*.odcs.json`): Evaluates the 5 canonical Silver Parquet families (`enr`, `cvr_canonical`, `geojson`, `pdf_reports`, `derived`) directly against shared ODCS v3.2.0 contracts via Data Design Kit (`ddk.odcs_sql_runner`) and DuckDB.
- **Gate 2 blind auditor** (`r2_silver_intake/cli/audit_silver_outputs.py`): Audits Silver Parquets in parallel via footer metadata and head-row peeks across visibility/PII isolation (including per-shard `invalid_raw_key_leak` scoping), header/banner integrity, CVR metadata & value hygiene, JSON blobs, `tabular_extreme_wide_singleton` detection, truncation cliffs, geo consistency, cluster fragmentation, expanded Rule 8 empty-string/derived null masking, default-enabled `--require-documented-provenance` enforcement, and Gate 6 `derived` disclosure control (`asserted=false`, `k >= 11` small-cell scan) before any R2 publish.
- **Fail-closed atomic publisher, reconciler & invalid-data ledger** (`publish_silver_release.py`, `reconcile_raw_archive.py`, `build_raw_invalid_inventory.py`): Shards oversized Parquets under the R2 single-PUT bound, verifies receipt SHA-256/MD5 checksums, uploads and prunes orphans concurrently under rate-limit pacing, emits an untruncated `eavs_silver_lineage.v1` companion lineage sidecar with live `.sha256.json` hydration under `--merge-live` (replacing `[:200]` truncation), preserves per-runner `wave_meta` (including `sqlite`) under `pipeline_stats_by_runner` across `--merge-live`, supports cluster-index carry-forward (including when `--no-auto-rebuild-indexes` is set) with detached monotonic release seals (`manifests/seals/`), reconciles `manifests/raw_archive_manifest.v1.json` against live R2 with zero drift, and compiles unified provenance and raw-invalidity coverage across public, private, and pre-normalized tiers.
- **Offline-first Silver-to-Gold DuckDB rollup CLI** (`build_silver_gold_rollups.py` facade over cohesive siblings `silver_gold_rollup_schemas.py`, `silver_gold_rollup_io.py`, `silver_gold_rollup_cvr.py`, `silver_gold_rollup_enr_cov.py`, `silver_gold_rollup_gates.py`, and `silver_gold_rollup_guards.py`): Reads verified public `cvr_canonical`, `enr`, and `*_summary.parquet` `pdf_reports` from local cache (never DuckDB `httpfs`), joins SHA-256-verified `eavs-clc` benchmarks, emits 4 deterministic single-file Tier-C mirror Parquets (`silver_cvr_county_forensics_rollup.parquet`, `silver_cvr_ballot_method_rollup.parquet`, `silver_enr_ballot_mode_rollup.parquet`, `silver_coverage_rollup.parquet`) plus `mirror_manifest.json`, and enforces 10 fail-closed gates (schema/PKs, size & host-path leak guard, non-pooled `source_trust`, no fake `0.0%` residuals, RCV rank-1 conservation & multi-seat isolation, two-sided `k >= 11` + multi-row complementary suppression, reconciliation & zero benchmark fanout, ENR no-double-count & certification, private-enclave/Nationscape/`_tables.parquet` exclusion, and determinism + `MIRROR_KEY_RE`).
- **Cast vote records.** The rollup hides overvote counts from 1 to 10 and their paired undervotes. Showing the latter alongside the combined count would reveal the hidden number. It also hides small combined counts and their rates for these records. A reported zero stays zero. The county and district answers repeat this protection for older files and fractional allocations.
- **Apple Silicon `fast-ocr` PDF normalization** (`normalize_r2_pdf_ocr.py`, `normalize_r2_archive_pdfs_ocr.py`): Runs local `fast-ocr` (with Tesseract fallback) across standalone, archive-embedded, chunked, and private-enclave PDFs with batch checkpointing (`--resume`).

## Public promotion

Supply `--schema-catalog` to `promote-enclave`. Each source needs a recognized public
`license_class`. The promoter checks the catalog, receipts and Parquet source columns.
The same rules apply to limited runs, repairs and pre-normalized files. A restricted or
unknown license, an unchecked binary or a review hold blocks promotion. Resolve the source
review before retrying. The intake option `--allow-license-restricted-zero-pii` cannot clear
a source for public promotion.

The private promotion dry run reads `manifests/schema_catalog.parquet` and checks each
raw input separately. A public license on the artifact cannot clear a missing or held source.

The public audit checks for restricted licenses, quarantine holds and incomplete scans on
every file, including files without a promotion checksum. It follows nested receipt inputs
back to the source catalog. The publisher also rechecks sources when attaching or carrying
forward a pre-normalized index. For derived mail tables, Gate 6 checks counts a reader can recover
by subtracting returns and substitutions from issued ballots or cures from counted ballots.
A county total can also identify a single named race group even if all its counts are blank.
Gate 6 and the promotion audit reject these rows with `single_group_stratum_disclosure`.
Before exporting disparities, call `k11_strata.suppress_sparse_strata` on the complete table.
It checks each place, year, channel, outcome and estimation method separately.
It omits that combination when fewer than two groups have data or only one group
remains hidden. Apply it before splitting the file into parts.
The NC arrival table can instead hide both labels behind `ALL_SUPPRESSED`.

## Public PDFs and release carry-forward

Both public optical character recognition (OCR) runners check source restrictions before
downloading files or reusing checkpoints. The archive runner also checks the parent and
its parts. Review `pre_skipped` for denied keys and reasons. Native extraction requires
a verified page count from `pdfinfo` and complete output from `pdftotext`. The table
extraction limit does not cap the privacy scan.

Run `--dry-run --merge-live` to preview exclusions. The public publisher checks each
prior table against its source list, the prior lineage file, the schema catalog and
the raw manifest when available. A truncated list needs a receipt with the same Parquet
SHA-256 and the complete set of cleared sources. The result and catalog list each
excluded Silver key, family, row count and reason in `carry_forward_exclusions`.
Excluded files stay out of the new catalog, lineage file and cluster indexes.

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
uv run python -m r2_silver_intake.cli.build_silver_gold_rollups --help
uv run python -m r2_silver_intake.cli.reconcile_raw_archive --help
uv run python -m r2_silver_intake.cli.build_raw_invalid_inventory --help
```

### Check a replay against a local baseline

```sh
uv run python -m r2_silver_intake.cli.audit_silver_outputs \
  --silver-root candidate/silver/v1 --baseline-dir previous/silver/v1 --out audit.json
```

`--baseline-dir` matches Parquet tables by relative path and groups `__partNNN` shards.
The audit exits 1 for an empty baseline, a symlink in either tree, a failed comparison,
a missing or added table, or a change to a schema, row count, key or value.
Use `--allow-added-tables` for intentional additions. Every baseline table must still
match. The report lists new tables in `replay_diff.added_tables` in either mode.

For equal-size tables, `unmatched_rows` counts baseline rows missing from the candidate,
including duplicates. It is null when another check already failed. Omit
`--baseline-dir` for the usual audit.

## Tests & lint

```sh
uv run ruff check .
uv run ruff format --check .
EAVS_REQUIRE_DDK_QUALITY=1 uv run pytest
```
