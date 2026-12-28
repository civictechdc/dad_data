# Tools & Silver Intake Pod Brief (`docs/context/tools.md`)

- **Owned paths:** `tools/**` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`)
- **Last verified commit:** `2054293` (2026-12-28)
- **Expert pod:** `expert-silver-tools`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [site.md](site.md) · [eavs-upstream.md](eavs-upstream.md) · [devops-infra.md](devops-infra.md)

## Mental Model

`tools/` houses five standalone, independently locked subprojects isolated from the lean root `dad_data` environment and tested together in `.github/workflows/tools.yml`.
`r2_silver_intake/` (92 `.py` files, 126,673 LOC non-venv, 5 `*.odcs.json` contracts, 44 test files) unpacks, classifies, PII-gates, normalizes, audits, and publishes raw R2 civic archives into silver Parquet releases.
`voter_panel_partner_kit/` exports partner voter-panel churn aggregates with state schema presets, optional Splink probabilistic linkage, and PII fail-closed checks.
`nc_mail_arrival/` (AGPL-3.0) streams NC absentee ballot ZIPs and applies `k=11` primary + complementary cell suppression before emitting mail-arrival aggregates.
`survey_error_evidence/` (613L) builds an Excel forensic workbook tracing EAVS time-series errors back to replication inputs and moved rows.
`wait_time_poller/` is a Cloudflare Worker (Cron every 5 min, D1 calendar/backoff + immutable gzipped R2 NDJSON) that imports feed config and PII normalization directly from `site/`.

## Architecture & Key Anchors

- `r2_silver_intake` core intake & release CLIs:
  - `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE` & `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:is_license_restricted` (1,314L) — license classification, SSN/hard-PII/IP/GIS audit column drop rules, and statutory flag distinctions.
  - `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:SilverFamilyTarget` & `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:load_silver_contracts` (746L) — ODCS contract gate across 5 silver families (`enr`, `cvr_canonical`, `geojson`, `pdf_reports`, `derived`).
  - Silver-to-Gold bridge (`tools/r2_silver_intake/r2_silver_intake/intake/`): `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge.py` (48L facade preserving exact 16-symbol `__all__`), `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_trust.py:infer_source_trust` & `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_trust.py:enforce_trust_reconciliation` (191L), `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_geo_tables.py:CURATED_GEO_PATH_OVERRIDES` & `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_geo_tables.py:load_default_county_crosswalk` (393L, backed by `tools/r2_silver_intake/r2_silver_intake/intake/data/counties_2022.json`), `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_geo.py:resolve_silver_geo` (795L), and `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_dedup.py:select_canonical_cvr_keys` & `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge_dedup.py:is_partial_cvr_coverage` (824L).
  - `tools/r2_silver_intake/r2_silver_intake/intake/json_pii_scan.py:normalize_r2_key_path`, `tools/r2_silver_intake/r2_silver_intake/intake/json_pii_scan.py:scan_json_pii_keys_recursive`, & `tools/r2_silver_intake/r2_silver_intake/intake/json_pii_scan.py:assert_dominion_json_pii_clean` (196L) — stdlib-only backslash/repeated-slash path canonicalization and exhaustive depth-bounded (`max_depth=16`) recursive JSON PII key scanning shared across `oracle.py` (1,378L), `overrides.py` (238L), `pii_policy.py` (1,314L), `schema_probe.py` (1,457L), and `cvr_canonical.py`.
  - `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:decompress_bytes_if_needed`, `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:decompress_member_bytes`, & `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:read_decompressed_head` (123L) — bounded gzip/bz2 decompression (`DEFAULT_MAX_DECOMPRESSED_BYTES = 256 MiB`, `CorruptCompressedStreamError`) and streaming head-read helpers avoiding `> 16 KiB` `.csv.gz`/`.csv.bz2` truncation drops and uncaught corrupt bz2/gzip crashes.
  - `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py:is_private_enclave_r2_key`, `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py:_apply_k11_and_complementary_suppression`, & `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py:validate_gate_06_k11_and_complementary_suppression` (456L) — carved pure guards for `build_silver_gold_rollups.py` (2,694L, down from 2,886L): multi-row `k >= 11` residual/slack closure, finite top-contest write-in masking (`mask_writein_votes_k11`), backslash/case-insensitive `silver_private`/`_tables.parquet` guards, and underscore-safe token classification.
  - `tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:DEFAULT_SHARD_MAX_BYTES` (3,418L) — 180 MiB shard cap / 135 MiB target, private-enclave guard, and seal manifest publisher.
  - `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_CATALOG_DATASET` & `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:CONTROL_PLANE_KEYS` (894L) — R2 bucket/prefix constants (`dad-spicygov-raw`, `silver/`, `silver_private/`, `eavs-clc`), `\A...\Z` digest regexes (`HEX_MD5_RE`, `HEX_SHA256_RE`), and `build_wave4c_catalog`.
  - Large adapters: `tools/r2_silver_intake/r2_silver_intake/intake/adapters/archive_unpacker.py:classify_empty_cvr_zip_reason` (6,496L), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:_strip_header_bom` (5,836L), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py:unwrap_excel_formula_literal` (4,151L).
  - Heavy CLIs: `normalize_r2_private_enclave.py` (5,781L), `normalize_r2_chunked.py` (5,339L), `normalize_r2_silver.py` (4,207L), `promote_h1_ring0.py` (3,273L).
- `voter_panel_partner_kit`:
  - `tools/voter_panel_partner_kit/export_partner_churn.py:assert_voter_aggregate_pii_clean` & `tools/voter_panel_partner_kit/export_partner_churn.py:build_partner_odcs_contract` (2,363L).
  - `tools/voter_panel_partner_kit/state_schema_presets.py:_build_ga_county_map` (963L); `tools/voter_panel_partner_kit/splink_linkage.py:is_splink_available` (467L).
- `nc_mail_arrival`:
  - `tools/nc_mail_arrival/suppression.py:apply_k11_primary_and_complementary_suppression`, `tools/nc_mail_arrival/suppression.py:validate_k_threshold`, & `tools/nc_mail_arrival/suppression.py:suppress_nc_mail_race_k11` (678L) — fail-closed `k >= 11` primary, 2D complementary, residual-slack, and `ALL_SUPPRESSED` rollover disclosure engine.
  - `tools/nc_mail_arrival/zip_filters.py:is_ignored_zip_member` & `tools/nc_mail_arrival/zip_filters.py:select_nc_zip_csv_members` (35L) — normalizes `\` -> `/` and skips directories, `__MACOSX/`, `._*` AppleDouble forks, and OS metadata files.
  - `tools/nc_mail_arrival/reingest_nc_mail_dates.py:stream_nc_absentee_source` & `tools/nc_mail_arrival/reingest_nc_mail_dates.py:rebuild_nc_aggregates_from_panel` (1,388L; re-exports `suppression` & `zip_filters` facade symbols).
  - `tools/nc_mail_arrival/helpers.py:assert_entity_grain_pii_clean` (1,160L).
- `survey_error_evidence`: `tools/survey_error_evidence/evidence.py:zeros_2006` (613L).
- `wait_time_poller`: `tools/wait_time_poller/src/index.ts:assertDeployableWranglerConfig` & `tools/wait_time_poller/src/index.ts:resolvePollTierMode` (1,094L); `tools/wait_time_poller/wrangler.jsonc` (57L, placeholder `database_id`); `tools/wait_time_poller/schema.sql` (40L).

## Invariants & Gotchas

- **Cross-pod contract:** `wait_time_poller` imports `site/src/normalize.ts` and `site/src/data/feeds.json` (`expert-site` owns both); edit them in `site/`, never fork copies into `tools/`.
- **Worker not deployed:** `wrangler.jsonc` still holds `PLACEHOLDER_D1_DATABASE_ID` (`00000000-...`); `POST /canary` fails closed (`503`) without `MANUAL_CANARY_TOKEN`, and Free tier caps at 10 staging feeds (`free_staging_canary`).
- **Privacy & suppression non-negotiables:** `nc_mail_arrival` (`tools/nc_mail_arrival/suppression.py:validate_k_threshold`) fails closed on any non-`int`, `bool`, or `< 11` `threshold` or `min_threshold` (even on empty DataFrames), rejects null/non-integer/negative counts and missing required or row-level suppress columns, enforces residual-slack `>= k` (or full-stratum `ALL_SUPPRESSED` rollover) across both `ballots_sent`/`ballots_returned` and all 8 `NC_RACE_K11_STRATUM_COMPLEMENTARY_COLS` (including `arrived_post_eday`/`share_arrived_by_t0` and `ballots_cured <= ballots_accepted` parent/pair coupling), promotes rows to `k_suppressed=True` if a row-level column or zero parent is hidden, and skips `__MACOSX/` + `._*` AppleDouble + directory ZIP entries (`\` -> `/` normalized) in `tools/nc_mail_arrival/zip_filters.py:select_nc_zip_csv_members`; `r2_silver_intake` never mixes `silver_private/` into public releases; `voter_panel_partner_kit` runs `assert_voter_aggregate_pii_clean` before export.
- **Silver-to-Gold bridge fail-closed invariants:** `gold_bridge_trust.py` checks `mirrors?` per path segment (outside `_SAFE_MIRROR_PATH_SEGMENTS`) and in `source_group` (outside `_SAFE_MIRROR_GROUPS`, even under safe containers or `round1_open_mirrors/minneapolis_official_cvr/`), demotes unrecognized non-empty trust tiers to `unverified_third_party_mirror`, and rejects empty/unknown trust in `enforce_trust_reconciliation`; `gold_bridge_geo.py` ignores non-state prefixes (`_NON_STATE_PREFIX_RE`, e.g., `in_person_*`) and skips all `_SPECIAL_JURISDICTIONS` entries on cross-state mismatch; `gold_bridge_dedup.py` normalizes backslashes before every oracle/override lookup, preserves CamelCase `PartN` / `part_N` / `part-N` (ignoring `department2`/`DEPARTMENT2`), scopes `is_partial_cvr_coverage` to logical `(folder, stem)` series (stripping chunked `.partNNN` suffixes, failing closed on single-key `part2+`), enforces hard oracle gates before `KNOWN_DUPLICATE_MIRROR_KEYS` > `superseded_skip` > `DUPLICATE*`/`MISLABELED*`, and gates keeper linkage on `allow_geo_dedup`, non-empty `geo_code`, no `split_guard`, and unique survivor (`""` for hard non-dedup gates).
- **macOS `/tmp` symlink caveat:** Pass `TMPDIR=/private/tmp` when running `survey_error_evidence` (and path-validating intake tests) on macOS.
- **Live catalog compatibility:** `DEFAULT_CATALOG_DATASET = "eavs-clc"` and `bucket = "eavs-clc-raw"` remain in `r2_silver_intake` CLI defaults — do not rename without coordinated R2 migration (see [TRADEOFFS.md](TRADEOFFS.md) §4).
- **Silver-to-Gold rollup & intake fail-closed guards:** `silver_gold_rollup_guards.py` enforces multi-row `k >= 11` residual + full-`sup_cnt` slack closure (`residual >= 11` and `residual - (sup_cnt - 1) >= 11`, masking sub-11 `county_total_ballots` to `None`), strict `is_suppressed <-> suppression_reason` bijection, finite `top_contest_ballots_evaluated` write-in bounds (`mask_writein_votes_k11`), backslash/case-insensitive `silver_private`/`_tables.parquet` checks (`select_catalog_artifacts` & Gate 9), and underscore-safe token regexes; `json_pii_scan.py` canonicalizes `\`/`//`/leading `/` + case-insensitive fallbacks across `oracle.py`, `overrides.py`, `pii_policy.py`, and `cvr_canonical.py`, exhaustively scans JSON/Dominion CVRs up to `max_depth=16`, and propagates PII refusal `ValueError`s out of nested ZIP/tar loops; `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:read_decompressed_head` streams gzip/bz2 headers and bounds full decompression (`256 MiB`, `CorruptCompressedStreamError`) so `> 16 KiB` `.csv.gz`/`.csv.bz2` files never drop with `EOFError`.

- **CI system deps:** `r2_silver_intake` CI installs `poppler-utils`, `tesseract-ocr`, `qpdf`, `unzip`, DuckDB CLI `v2.0.1` (`spatial`), and sets `EAVS_REQUIRE_DDK_QUALITY=1`.

## DI Seams & Test Surface

- Each tool runs from its own directory using its own lockfile:
  - `cd tools/wait_time_poller && npm run typecheck && npm test` (Vitest inside `@cloudflare/vitest-plugin`).
  - `TMPDIR=/private/tmp uv run --directory tools/survey_error_evidence --locked pytest -v`
  - `uv run --directory tools/voter_panel_partner_kit --locked pytest`
  - `uv run --directory tools/nc_mail_arrival --locked pytest`
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest` (+ `ruff check . && ruff format --check .`).
- Optional-dep seam: `tools/voter_panel_partner_kit/splink_linkage.py:is_splink_available` isolates optional Splink/DuckDB runtime.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Dependency isolation | Per-tool lockfiles (`--locked` / `npm ci`) | Monolithic root `uv.lock` — pulls `poppler`/`tesseract`/`splink`/Wrangler into lean CI | [TRADEOFFS.md](TRADEOFFS.md) §5 |
| Poller R2 writes | Conditional write-once R2 ticks in `wait_time_poller` | Read-modify-write state blobs — contention during 5-min Cron runs and higher subrequest spend | `tools/wait_time_poller/src/index.ts:resolvePollTierMode` |
| Feed PII filtering | Positive edge allowlist imported from `site/src/normalize.ts` | Blocklist-only stripping — leaks newly added county staff/editor/POC fields | `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` |

## Refactor Backlog

- **Monolith seam extraction (`r2_silver_intake`):** `archive_unpacker.py` (6,496L), `cvr_canonical.py` (5,836L), `normalize_r2_private_enclave.py` (5,781L), `normalize_r2_chunked.py` (5,339L), `normalize_r2_silver.py` (4,207L), `tabular.py` (4,151L), `publish_silver_release.py` (3,418L), `promote_h1_ring0.py` (3,273L), and `build_silver_gold_rollups.py` (2,694L) — enforce strict no-growth ratchet and split cohesive helpers when fixing bugs.
- **Legacy `eavs_clc` references (with `expert-eavs-upstream`):** Decouple safe `urn:eavs-clc:*` contract/helper IDs, decide whether `moved_rows.csv` (`tools/survey_error_evidence/README.md`) should vendor/migrate locally, and track unmigrated `wait_times_ingest.py` (`tools/wait_time_poller/README.md`).
- **Partner kit / poller growth:** `export_partner_churn.py` (2,363L) and `wait_time_poller/src/index.ts` (1,094L) merit seam extraction (YAML/ODCS builders; adapter dispatch vs. D1/R2 persistence) on the next feature touch.
