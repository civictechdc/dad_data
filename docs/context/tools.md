# Tools & Silver Intake Pod Brief (`docs/context/tools.md`)

- **Owned paths:** `tools/**` (`r2_silver_intake`, `panel_k11_rollups`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`)
- **Last verified commit:** `bb17a02a` (2026-12-29)
- **Expert pod:** `expert-silver-tools`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [site.md](site.md) · [eavs-upstream.md](eavs-upstream.md) · [devops-infra.md](devops-infra.md) · [r2-corpora.md](r2-corpora.md)

## Mental Model

`tools/` houses six standalone subprojects isolated from the lean root `dad_data` environment (five locked tool packages tested in `.github/workflows/tools.yml`, plus standalone pure-Python/DuckDB `panel_k11_rollups/` tested in root `tests/test_panel_k11_rollups.py`).
`r2_silver_intake/` (`80` package `.py` files, `6` `*.odcs.json` contracts incl. `silver_sqlite_evid.odcs.json`, `62` test files) unpacks, classifies, PII-gates, normalizes, audits, and publishes raw R2 civic archives into Silver Parquet releases and Tier-C Gold mirrors.
`panel_k11_rollups/` (`3` modules: `suppression.py` `566L`, `exporters.py` `603L`, `cli.py` `67L`) exports `7` Ring-1 `k>=11` voter/absentee panel rollups (ME, UT, NV-Washoe) with 2D complementary + cumulative snapshot-pair differencing suppression.
`voter_panel_partner_kit/` exports partner voter-panel churn aggregates with state schema presets, `linkage_diagnostics.py` (`276L`), optional Splink linkage, and PII fail-closed checks.
`nc_mail_arrival/` (AGPL-3.0) streams NC absentee ballot ZIPs with `k=11` primary + complementary cell suppression; `survey_error_evidence/` (`705L`, reads `sources/survey_moved_rows.csv`) builds an Excel forensic workbook tracing EAVS time-series errors.
`wait_time_poller/` is a Cloudflare Worker (Cron every 5 min, D1 calendar/backoff + immutable gzipped R2 NDJSON + read-only `GET /latest`) importing feed config and PII normalization directly from `site/`.

## Architecture & Key Anchors

- `r2_silver_intake` core intake, Wave 1–3 safety/audit/builder seams & release CLIs:
  - `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE` & `is_license_restricted` (`1,314L`) — 2-ring license classification and SSN/hard-PII/IP/GIS audit column drops.
  - `tools/r2_silver_intake/r2_silver_intake/intake/archive_safety.py:ZipMemberBudget`, `TarArchiveBudget`, `is_archive_safety_error`, & `combine_or_fold_wide_frames` (`658L`, `1ff5ee6`/`f2da00a`, `dd-h5wc`/`dd-qib7` closed) + `tools/r2_silver_intake/r2_silver_intake/cli/_cvr_archive_helpers.py:sniff_cvr_zip_vendor_format` (`509L`) — unified bounded ZIP/tar streaming, lossless wide-union JSON folding, streaming non-`%PDF-` `.pdf` sniffing, comment/PI-safe Hart `<Cvr>` XML detection, and `UnsafeElectionMember`/`UnsafeElectionXML` propagation across all 6 runners/adapters.
  - `tools/r2_silver_intake/r2_silver_intake/intake/path_safety.py:safe_files` (`101L`, `dd-qfzi` closed) — shared `lstat`+`resolve` symlink-contained directory walker.
  - `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:load_silver_contracts` (`755L`) & `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_curated.py:run_curated_silver_odcs_gate` (`605L`, `d517893`, `55d45bd`) — ODCS contract gates across core + curated non-PDF Silver families (incl. `silver_sqlite_evid.odcs.json`).
  - `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:audit_replay_directories` (`696L`) — bounded DuckDB replay-regression gate wired into `tools/r2_silver_intake/r2_silver_intake/cli/audit_silver_outputs.py:audit_silver_directory` (`2,651L`) via `--baseline-dir`.
  - **Wave 1B dry-run audit & tar recovery (`6fc902d`, `1b7f47b`, `da3a9df`):** `tools/r2_silver_intake/r2_silver_intake/cli/reconcile_raw_archive.py` (`989L`, extended raw prefixes), `tools/r2_silver_intake/r2_silver_intake/cli/raw_disposition_taxonomy.py:build_r2_dedup_dryrun_plan` (`831L`), `tools/r2_silver_intake/r2_silver_intake/cli/private_silver_promotion.py:audit_private_silver_catalog` (`710L`), and `tools/r2_silver_intake/r2_silver_intake/intake/tar_cvr_recovery.py:TarCvrRecoveryResult` (`847L`, CRLF chunk-boundary hardened).
  - **Wave 2A selective backfill & flag rename (`d961b2b`, `c145457`, `da3a9df`):** `tools/r2_silver_intake/r2_silver_intake/cli/wave_d_selective_backfill.py:WaveDSlicePlan` (`899L`, read-only `--upload` refusal + fail-closed `comparison_errors`) and `all_precincts_reported`/`enr_all_precincts_reported` across `build_silver_gold_rollups.py` (`420L`), `silver_gold_rollup_enr_cov.py` (`672L`), `silver_gold_rollup_cvr.py` (`882L`), `silver_gold_rollup_guards.py` (`468L`), and `silver_gold_rollup_schemas.py` (`dwg-s565` closed).
  - **Wave 2B–3C offline Gold mirror builders (`28/28` mirrors = `6.88 MiB` uploaded in Wave 4C & live in `1ec2addd...`):**
    - Curated Silver topics (`d517893`, `55d45bd`, `serc3dd-43u2`): `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_curated_topics.py` (`233L`), `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_curated_builders_core.py:build_ces_state_year` (`532L`), `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_curated_builders_tally.py:build_openelections_county_summary` (`614L`), `silver_gold_curated_schemas.py` (`763L`).
    - Manski CD-ZCTA & LegiScan (`2484ae1`, `c95637d`, `fa6f64c`): `tools/r2_silver_intake/r2_silver_intake/cli/build_cd_manski_bounds.py:build_cd_manski_bounds` (`883L`), `tools/r2_silver_intake/r2_silver_intake/cli/build_legiscan_gold.py:build_legiscan_gold` (`903L`).
    - Federated FEC/IRS/FJC & SpicyGov/Citations (`0f581df`, `6b28ca7`, `27abe59`, `e01f81e`): `tools/r2_silver_intake/r2_silver_intake/cli/build_federated_rollups.py:build_all_mirrors` (`509L`, `+ federated_rollup_queries.py` `767L`, `+ federated_rollup_schemas.py` `360L`), `tools/r2_silver_intake/r2_silver_intake/cli/build_spicygov_civic_context.py:build_cisa_dotgov_coverage` (`563L`, `+ _spicygov_civic_sql.py` `446L`), `tools/r2_silver_intake/r2_silver_intake/cli/prose_citation_bridge.py:extract_prose_citations` (`419L`).
  - Silver-to-Gold bridge (`gold_bridge.py` `48L` facade, `gold_bridge_trust.py`, `gold_bridge_geo_tables.py`, `gold_bridge_geo.py`, `gold_bridge_dedup.py`, `gold_bridge_cycle.py`), `json_pii_scan.py`, `compression_utils.py`, `cli/__init__.py` (`966L`), `tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:DEFAULT_SHARD_MAX_BYTES` (`3,406L`).
  - Oversized adapters & CLIs (all shrunk or held flat under Wave 1A ratchet): `archive_unpacker.py` (`6,331L`), `cvr_canonical.py` (`5,544L`), `tabular.py` (`3,711L`), `json_structured.py` (`2,295L`), `enr.py` (`1,227L`), `geojson.py` (`945L`); `normalize_r2_private_enclave.py` (`5,715L`), `normalize_r2_chunked.py` (`5,285L`), `normalize_r2_silver.py` (`4,202L`), `promote_h1_ring0.py` (`3,265L`), `normalize_r2_archives.py` (`2,747L`), `_runner_common.py` (`2,255L`), `normalize_r2_json_and_rescues.py` (`1,846L`), `build_raw_invalid_inventory.py` (`1,530L`).
- `panel_k11_rollups`: `tools/panel_k11_rollups/suppression.py:suppress_2d_k11` (`566L`) & `tools/panel_k11_rollups/exporters.py:export_all_local_panels` (`603L`) — standalone Ring-1 `k>=11` exporter producing `7` ME/UT/NV-Washoe parquets (`0.05 MiB` staged).
- `voter_panel_partner_kit`: `tools/voter_panel_partner_kit/export_partner_churn.py:assert_voter_aggregate_pii_clean` (`2,238L`), `validation.py` (`75L`), `state_schema_presets.py` (`963L`), `tools/voter_panel_partner_kit/splink_linkage.py:is_splink_available` (`467L`), `linkage_diagnostics.py` (`276L`).
- `nc_mail_arrival`: `tools/nc_mail_arrival/suppression.py:apply_k11_primary_and_complementary_suppression` (`743L`), `zip_filters.py` (`51L`), `reingest_nc_mail_dates.py` (`1,384L`), `helpers.py` (`1,160L`).
- `survey_error_evidence`: `tools/survey_error_evidence/evidence.py:validate_moved_rows_csv` (`705L`, reads `sources/survey_moved_rows.csv`).
- `wait_time_poller`: `tools/wait_time_poller/src/index.ts` (`469L`), `tools/wait_time_poller/src/http.ts:assertDeployableWranglerConfig` (`515L`), `tools/wait_time_poller/src/storage.ts` (`207L`), `tools/wait_time_poller/src/latest.ts:updateLatest` (`286L`, consumed by `site/src/server/wait-times.ts`, `dd-oddw` closed).

## Invariants & Gotchas

- **Cross-pod contract:** `wait_time_poller` imports `site/src/normalize.ts` (`933L`), `site/src/tenex-text.ts:sanitizeTenexText`, and `site/src/data/feeds.json` (`expert-site` owns all three); edit them in `site/`, never fork copies into `tools/`.
- **Worker not deployed:** `wrangler.jsonc` holds `PLACEHOLDER_D1_DATABASE_ID`; `POST /canary` fails closed (`503`) without `MANUAL_CANARY_TOKEN`, and Free tier caps at 10 staging feeds (`free_staging_canary`).
- **Privacy & `k >= 11` disclosure non-negotiables:**
  - `nc_mail_arrival` (`tools/nc_mail_arrival/suppression.py:validate_k_threshold`) fails closed on any non-`int`/`bool`/`< 11` threshold, enforces 2D primary + complementary + residual-slack `>= k` + `ALL_SUPPRESSED` rollover across ballots and all 12 `NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS`, and skips unsafe ZIP paths / AppleDouble forks (`zip_filters.py`).
  - `panel_k11_rollups` (`tools/panel_k11_rollups/suppression.py:suppress_2d_k11`, `7b8ddf7`, `87c77b3`) enforces pairwise cumulative snapshot-date differencing inside the 2D complementary + rollover fixed-point loop plus cross-table `ballot_status` marginals (zero-shared-code attacker suite in `tests/test_panel_k11_rollups.py`).
  - `r2_silver_intake` never mixes `silver_private/` into public releases (`tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py:is_private_enclave_r2_key`); `voter_panel_partner_kit` runs `assert_voter_aggregate_pii_clean` before export; `tools/r2_silver_intake/r2_silver_intake/cli/build_spicygov_civic_context.py:assert_zero_email_pii` & `assert_plain_english_cisa_copy` enforce zero email PII and non-security-score CISA copy.
- **Wave 2A precinct reporting & read-only backfill (`dwg-s565`, `da3a9df`):** `enr_all_precincts_reported` uses ALL-row conjunction (`tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_enr_cov.py:_build_enr_rollup`); `silver_gold_rollup_schemas.py` keeps legacy read-fallback aliases while default Gate 1/8 fail closed on legacy writes. `wave_d_selective_backfill.py` refuses `--upload` with `PermissionError` and fails closed on non-empty `comparison_errors`.
- **Silver-to-Gold bridge, CVR & ballot privacy:** `gold_bridge_trust.py`, `gold_bridge_geo.py`, and `gold_bridge_dedup.py` enforce fail-closed trust tiers, canonical backslash normalization, and logical `(folder, stem)` CVR series checks; `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_cvr.py:_finalize_cvr_tables` enforces `k>=11` ballot-method suppression (`test_ballot_method_k11_attacker.py`) and preserves fallback turnout benchmarks separately from single-winner residuals.
- **Public Ring-0 ODCS audit on private->public Silver promotion (`dd-mpud`):** Zero PII (`pii_policy.py`) is necessary but NOT sufficient to promote `silver_private/v1/` -> `silver/v1/`. Always run `tools/r2_silver_intake/r2_silver_intake/cli/audit_silver_outputs.py:audit_silver_directory` (`visibility="public"`, receipts & provenance required) before copying (Wave 4C caught `4` zero-PII legacy `ess_cvr_xlsx` CVRs leaking `Unnamed: N` into `contest_name` across `93,159` votes). Never silence `Unnamed: N` via `None` null-out (`promote_h1_ring0.py`); forward-fill merged ES&S headers at parse time instead.
- **Archive & path safety:** All 6 intake runners share `archive_safety.py` (bounded ZIP/tar reads, non-`%PDF-` stream sniffing, comment-safe Hart `<Cvr>` detection, `is_archive_safety_error` re-raise) and `tools/r2_silver_intake/r2_silver_intake/intake/path_safety.py:safe_files` (`lstat`+`resolve` symlink containment); `prose_citation_bridge.py` scans prose-only allowlists and excludes `answers/assets/upstream_errata.csv` & non-RefSpec state EOs/P.L.s.
- **macOS `/tmp` symlink caveat & live catalog compatibility:** Pass `TMPDIR=/private/tmp` for path-validating tests on macOS; keep `DEFAULT_CATALOG_DATASET = "eavs-clc"` in `cli/__init__.py` without coordinated R2 migration ([TRADEOFFS.md](TRADEOFFS.md) §4).
- **CI system deps:** `r2_silver_intake` CI installs `poppler-utils`, `tesseract-ocr`, `qpdf`, `unzip`, DuckDB CLI `v2.0.1` (`spatial`), and sets `EAVS_REQUIRE_DDK_QUALITY=1`.

## DI Seams & Test Surface

- Run each subproject with its own lockfile:
  - `cd tools/wait_time_poller && npm run typecheck && npm test`
  - `TMPDIR=/private/tmp uv run --directory tools/survey_error_evidence --locked pytest -v`
  - `uv run --directory tools/voter_panel_partner_kit --locked pytest`
  - `uv run --directory tools/nc_mail_arrival --locked pytest`
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest` (`62` test files) `+ ruff check . && ruff format --check .`
  - Root panel suite: `uv run pytest tests/test_panel_k11_rollups.py` (`1,701L`, zero-shared-code attacker tests).
- Disclosure checks: `tools/nc_mail_arrival/tests/nc_k11_invariants.py:assert_duckdb_invariants` + `tools/nc_mail_arrival/tests/test_nc_k11_attacker.py:small_counts`; `tools/r2_silver_intake/tests/test_ballot_method_k11_attacker.py`.
- Optional-dep seam: `tools/voter_panel_partner_kit/splink_linkage.py:is_splink_available`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Dependency isolation | Per-tool lockfiles (`--locked` / `npm ci`) | Monolithic root `uv.lock` — pulls `poppler`/`tesseract`/`splink`/Wrangler into lean CI | [TRADEOFFS.md](TRADEOFFS.md) §5 |
| Poller R2 writes | Conditional write-once R2 ticks in `wait_time_poller` | Read-modify-write state blobs — contention during 5-min Cron runs and higher subrequest spend | `tools/wait_time_poller/src/http.ts:resolvePollTierMode` |
| Feed PII filtering | Positive edge allowlist imported from `site/src/normalize.ts` | Blocklist-only stripping — leaks newly added county staff/editor/POC fields | `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` |
| Wave 1B–3C dry-runs | Read-only dry-run receipts & local staged mirrors (`0` live R2 writes) | Direct unreviewed R2 writes/deletes — risks corrupting manifests or leaking Ring-1 enclaves | `tools/r2_silver_intake/r2_silver_intake/cli/wave_d_selective_backfill.py:WaveDSlicePlan` |

## Refactor Backlog

- **Near-1,000L watch (carve before growing):** `tools/r2_silver_intake/r2_silver_intake/cli/reconcile_raw_archive.py` (`989L`), `cli/__init__.py` (`966L`), `build_legiscan_gold.py` (`903L`), `wave_d_selective_backfill.py` (`899L`), `build_cd_manski_bounds.py` (`883L`).
- **God-file no-growth ratchets:** `archive_unpacker.py` (`6,331L`), `normalize_r2_private_enclave.py` (`5,715L`), `cvr_canonical.py` (`5,544L`), `normalize_r2_chunked.py` (`5,285L`), `normalize_r2_silver.py` (`4,202L`), `tabular.py` (`3,711L`), `publish_silver_release.py` (`3,406L`), `promote_h1_ring0.py` (`3,265L`), `export_partner_churn.py` (`2,238L`), and `tests/test_panel_k11_rollups.py` (`1,701L`) — enforce strict no-growth and split cohesive helpers on every touch.
- **Silver Release 4 (`dd-mpud`) & cross-snapshot `k >= 11` parity:** Fix ES&S multi-vote XLSX header forward-fill (`cvr_vendor_fixes.py`), replace silent `None`-nulling in `promote_h1_ring0.py`, re-parse the `4` held CVRs (`230,471` rows), bundle with the `14` verified Wave D candidate tables (`205,463` rows) into atomic `publish_silver_release.py` Release 4 (`release_ordinal = 4`), and audit `voter_panel_partner_kit` + `nc_mail_arrival` against `panel_k11_rollups` cross-snapshot `(t_i, t_j)` hidden-delta closure.
