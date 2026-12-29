# Quality & Publish Pod Brief (`docs/context/quality-publish.md`)

- **Owned paths:** `publish.py`, `publish_gates.py`, `catalog_links.py`, `catalog.json`, `publishers.json`, `sources/survey_*` (85 files), `answers/assets/**`, `tests/test_publish.py`, `tests/test_publish_gates.py`, `tests/test_catalog_links.py`, `tests/test_survey_rules.py`, `tests/test_survey_136_138.py`, `tests/test_odd_survey_numbers.py`, `tests/test_corrections.py`, `tests/test_ways_of_voting.py`, `tests/test_wrong_rows.py`, `tests/test_survey_oom_parity.py`, `tests/test_survey_oom_twins.py`, `tests/test_survey_odd_offices_oom.py`, `tests/broken_rows.json`
- **Last verified commit:** `bf74bb5` (2026-12-29)
- **Expert pod:** `expert-quality-publish`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [ingestion.md](ingestion.md) · [site.md](site.md) · [devops-infra.md](devops-infra.md)

## Mental Model

This pod checks 33 survey tables with `survey.yml` and publishes the R2 catalog with `publish.py` (941L), `publish_gates.py` (119L) and `catalog_links.py`.
`publish.py` merges `out/answers/` into the live catalog (carrying over tables built elsewhere, e.g., survey tables), writes content-addressed immutable objects so older releases never break, verifies Parquet schema parity + HTTP readback, and swaps `ddk-catalogs/eavs-clc/current.json` atomically.
By default, `uv run python publish.py` rehearses the full release locally into `out/rehearsal` without touching live storage; `--publish` and `--restore ID` require R2 credentials.
Five stop conditions block both rehearsal and `--publish`: missing/stale `finished.json`, non-empty `wrong_rows`, unchecked replacement survey inputs (`survey_inputs_digest`), unaccepted value diffs vs. live (`expected_changes.json`), and a table that no link reaches (`unlinked_tables`).
DocSpec and the site build both read the corrections and evidence in `answers/assets/**`.

## Architecture & Key Anchors

- `publish.py:whole_answer` — custom `httpx` transport replacing DDK's default HTTP reader (which silently truncates responses at 8 MiB).
- `publish.py:ONLINE` — public `CloudflareR2StorageAdapter` wired with `whole_answer` and 120s timeout against `https://dad.spicygov.ai`.
- `publish.py:survey_inputs_digest` — imported from `read.py` to gate replacement of `timeseries`, `eavs_geo_bridge`, or `survey_changed_values`.
- `publish_gates.py` (119L) — pure acceptance-scoping and survey-freshness gates (`VALUE_RULES`, `SCHEMA_COLUMN_RULES`, `ROW_GROUP_RULES`, `SURVEY_FILES`, `validate_acceptance_caps`, `check_survey_freshness`), re-exported by `publish.py`.
- `publish.py:unchecked_survey` — delegates to `publish_gates.check_survey_freshness` with optional `root`/`inputs_digest` DI; fails closed on unreadable/non-list `*.downloads.json`, mismatched `inputs_sha256` (embedded preferred over sidecar), missing/non-file/stale (`st_mtime_ns < record`) parquets, or non-empty/non-dir/symlink sibling `failed/`.
- `publish.py:release` — reads `release.manifest.json` and `catalog.ddk.json` for a published release ID.
- `catalog.json` sets the destination, `added` and `retired` tables, `linked` relationships, `peers` and shared `concepts`. With `replaces: []`, `catalog_links.py:merge_concepts` adds the columns in `also` to an existing concept, as it does for the county and district residual vote rates.
- `catalog_links.py:add_links` requires `column`/`to_column` for a single field. For a composite key, use `columns`/`to_columns` with at least two names per list, no repeats and no surrounding whitespace. For a many-to-one link, match the full target key in order. The two ballot summaries match on `trust_lane` as well as year, state, place and election type. The coverage inventory uses only the latter four.
- `publish.py:retire_tables` drops links that lose any key column. After `read_peers` pins the other catalogs, `catalog_links.py:connect_tables` adds local and peer links before checking for unlinked tables.
- `publishers.json` (174L) — publisher URLs/licenses (`own` = CC BY 4.0 for compiled tables; upstream source licenses retained).
- Survey rules & assets: `sources/survey_numbers.json` (part of 85 `sources/survey_*` files: 46 `.json` plus `.sql`/`.csv`), `answers/assets/corrections.csv` (43,555L), `answers/assets/upstream_errata.csv` (3,934L), `answers/assets/maine_places.csv` (930L), `answers/assets/doubtful_numbers.csv` (515L, disjoint from `corrections.csv`), `answers/assets/ct_town_planning_region_fips.csv` (170L, vendored verbatim from `eavs_clc@b670ddbd07`), `answers/assets/historical_geo_overrides.csv` (95L, vendored verbatim from `eavs_clc@b670ddbd07`), `answers/assets/table_corrections.csv` (93L), `answers/assets/check_tests.csv` (10L), `answers/assets/state_files.csv` (2L).
- CI: `.github/workflows/check.yml`, `.github/workflows/survey.yml` (Monday 12:17 UTC, manual runs, and matching changes in PRs and pushes to `main` across 33 `survey_*` targets), `.github/actions/docspec/action.yml` (pinned `docspec-rs` commit `da0b6ff...`).

## Invariants & Gotchas

- **Never bypass `whole_answer`:** DDK's default HTTP reader truncates downloads silently at 8 MiB, which would corrupt large Parquet comparisons or catalog reads.
- **Keep `ddk-catalogs/eavs-clc/` live pointer intact:** `dad.spicygov.ai` and `vote.civictechdc.org` read `catalog.json`'s exact `pointer_key` and `release_prefix` (see [TRADEOFFS.md](TRADEOFFS.md) §4).
- **Optimistic concurrency on publish:** The pointer switch stops if another publish moved `current.json` in the meantime; never retry blindly without re-reading live state.
- **Cross-pod blast radius of `answers/assets/**`:** Edits to `corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, or `state_files.csv` also trigger `.github/workflows/site.yml` (copied into `site/dist/data/`).
- **Survey replacement rule:** Before `--replace timeseries.parquet` (or `eavs_geo_bridge`), `out/data` must hold a fresh passing `ddk run` for the `survey_*` tables matching `survey_inputs_digest`.
- **Links to SpicyEntities need the federation profile, in this order:** a release pins the peer catalog's checksum, and `ddk.federation` refuses to rebuild the shared graph for every catalog once that pin is stale ("Import pin mismatch"). After publishing here, and before the next SpicyEntities release, list both `…-to-spicyentities-entity-identifiers-funder-ein` IDs under `federatedImports["eavs-clc"]["spicyentities"]` in the federation profile (`deploy/spicygov/federation.json` in `data-design-kit`). Listing them before publishing fails too ("Missing or unusable federated imports").
- **A release replaces only the links that it makes:** `add_peer_links` makes the `funder_ein` links again and keeps every other link to another catalog, such as one by `recipient_ein`. A kept link needs its catalog under `peers` in `catalog.json`, or the release stops, because without the pin DDK refuses the whole catalog.
- **An EIN match isn't a merge:** SpicyEntities says that separate organizations can share a tax number. Keep both conditions (`entity_kind`, `source_system`) on EIN links; DDK refuses the link without them (`CATALOG-KEY-INCOMPLETE`).
- **No `publish.py --publish` or `--restore` without explicit user authorization.** Always rehearse first.
- **`expected_changes.json` acceptance scoping:** `publish_gates.VALUE_RULES` covers all 5 column+group rules (`IMPACT-DATA-{BLANK,CHANGED,FILLED,SHIFT,ZERO}` — requiring `column` even with `max_affected`), `SCHEMA_COLUMN_RULES` requires `column` unconditionally (`IMPACT-DATA-{COLUMN-LOST,TYPE}`), `ROW_GROUP_RULES` covers `GROUP-LOST`/`KEY-LOST`/`KEY-NEW`/`ROWS`, and unknown rules, malformed `accept`/item/`rule`/`group`, or non-dict/`null` entries fail closed. Contract-tested via AST against `ddk.table_compare`.
- **Two `table_corrections.csv` files (and `corrections.csv` distinction):** `answers/assets/table_corrections.csv` (93L, checked by `answers.py:unused_corrections` via `TABLE_CORRECTIONS` at `answers.py:L95`, `corrections` at `answers.py:L277-L308`, and `unused_corrections` at `answers.py:L322-L330`) is distinct from both `site/src/data/table_corrections.csv` (1,140L) and `answers/assets/corrections.csv` (43,555L, checked by `tests/test_corrections.py` and survey rules).
- **Curated-asset disjointness & canonical places:** `answers/assets/doubtful_numbers.csv` must stay strictly disjoint from `answers/assets/corrections.csv` across both `row` and `state_total` glob patterns (`tests/test_corrections.py:find_doubtful_correction_overlaps`); 10-digit remapped corrections (e.g., ME Old Town `2301955225` / Old Orchard Beach `2303155085`) must record canonical `canonical_geo_id` in `upstream_errata.csv` `places` so `known_errors.sql` -> `county_errors` and `site/` never misattribute errors to swapped counties (`tests/test_corrections.py:test_remapped_ten_digit_places_use_canonical_geo_id`).
- **Official counts.** `survey_unmarked_numbers` holds the rule `ways_fit_official_count`: where the state's own count stands in for an office's ballots, the unmarked ways of voting may not add up to over 5% more. A new official count needs a look at the ways of voting beside it.
- **State comparisons (#136).** `survey_state_files.sql` allows the larger of 10 or 5% of the state count. For `exact_canvass` gaps above 1,000, require at least three unmarked offices and a difference within two percentage points of their median for the same state, file, year and question. Only an exact canvass can trigger a retraction review. Check any replacement against the state count.
- **Missing breakdowns (#137, #138).** `survey_broken_lists.sql` also flags all-zero lists with at least two answers and at least 10 mail rejections when those unmarked reasons account for more than half the state's unmarked counts by reason in other years. Keep the rejection total. Lake County, Indiana, described incomplete tracking in its 2020 filing, so its 13 zeros have a separate explanation. For New Jersey in 2008 and 2010, omit both suspect notice outcomes for all 21 counties and the state. The survey cannot prove a swap.
- **DataFusion 4 GB `FairSpillPool` SQL invariants:** (a) avoid `median()` inside multi-operator joins like `sources/survey_traded_rows.sql` (use exact window-rank `row_number()`/`count()` with `CAST(floor(... / 2.0) AS BIGINT)` for DuckDB/DataFusion parity, `lead()` for nearby pairs, and single-pass `GROUPING SETS`); (b) keep small lookup/dimension tables on the build side via `RIGHT JOIN` in `sources/survey_usual_numbers.sql` (using window-rank leave-one-out bounds instead of `array_agg`) and `sources/survey_unmarked_numbers.sql`; (c) never put `JOIN survey_place_codes` inside `SELECT ... EXISTS (...)` across all 35 `sources/survey_*.sql` files (use outer `LEFT JOIN survey_place_codes` + `code.eavs_row_id IS NOT NULL AND EXISTS (...)`); (d) DataFusion inlines every CTE reference without materialization, so keep heavy aggregations single-reference (`1x`) and replace 8M-row `LEFT JOIN survey_unmarked_numbers` / `survey_usual_numbers` build sides and multi-inlined window CTEs with single-pass `UNION ALL` + `GROUP BY` and question-scoped medians (`sources/survey_odd_states.sql`, `sources/survey_broken_lists.sql` 278L, `sources/survey_proven_totals.sql` 292L, `sources/survey_odd_offices.sql` 592L; on the successful local 33-target run, the peaks for the last three tables were 1,873, 1,311 and 1,438 MiB respectively).

## DI Seams & Test Surface

- Storage adapters (`LocalFilesystemStorageAdapter`, `CloudflareR2StorageAdapter`, `R2S3StorageAdapter`), `http_transport=whole_answer`, and optional `expected_path` / `root` / `inputs_digest` kwargs on `publish.unexpected_changes` / `publish.unchecked_survey` allow offline DI testing without live R2 credentials or monkey-patching.
- `tests/test_catalog_links.py` builds and reads a DDK catalog offline with local Parquet files and checks that DDK rejects a reordered target key.
- Fast tests:
  - `uv run pytest tests/test_publish.py tests/test_publish_gates.py tests/test_catalog_links.py tests/test_survey_rules.py tests/test_survey_136_138.py tests/test_odd_survey_numbers.py tests/test_corrections.py tests/test_wrong_rows.py tests/test_survey_oom_parity.py tests/test_survey_oom_twins.py tests/test_survey_odd_offices_oom.py`
  - `uv run ruff check . && uv run ruff format --check .`
- Regression fixture: `tests/broken_rows.json` (703L) anchors `tests/test_wrong_rows.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Publish safety default | Rehearsal-by-default CLI (`--publish` required for R2 writes) | Publish-by-default — invites accidental live catalog swaps | `publish.py` · [TRADEOFFS.md](TRADEOFFS.md) §6 |
| Race-standard concept | One URN, `urn:ddk:eavs:concept:race-taxonomy-vintage`, set in `catalog.json:concepts` | `race-schema-vintage` as the kept name — 3 live columns against 8, and the tools already write the other | `catalog_links.py:merge_concepts` |
| Links to other catalogs | Declared here as DDK imports, made again for each release | A row in the federation profile — DDK prefers a link its publisher declares; a direct join to `dim_cd_119` for postal districts — a different geography | `catalog_links.py:add_peer_links` |
| Retired table handling | Content-addressed objects + `retired` list in `catalog.json` | Deleting old Parquet objects — breaks pinned historical releases | `catalog.json` |
| `docspec-rs` CI build | Pinned commit at `opt-level=1` (~20m cached) | Full `opt-level=3` release compile — slower CI with minimal win on small tables | `.github/actions/docspec/action.yml` |

## Refactor Backlog

- **Near-1,000L watch:** `publish.py` (941L, down from 993L after carving `publish_gates.py`) still warrants carving catalog assembly/metadata formatting (`add_texts` and what it calls) vs. R2 verification/pointer-swap helpers on future large edits. Links and concepts are in `catalog_links.py`.
- **Large rule test files:** `tests/test_survey_rules.py` (1,640L, 48 test functions) and `tests/test_odd_survey_numbers.py` (1,658L, 52 test functions) — prefer new focused modules over appending further monolithic suites.
- **Asset hygiene:** Audit `answers/assets/table_corrections.csv` (93L) via `answers.py:L95` (`TABLE_CORRECTIONS`), `answers.py:L277-L308` (`corrections`), and `answers.py:L322-L330` (`unused_corrections`) and audit `answers/assets/corrections.csv` (43,555L) separately via `tests/test_corrections.py` / survey rules.
