# Unwired Surface & Juice Audit Brief (`docs/context/juice.md`)

- **Owned paths:** Read-only across `dad_data` (`sources/`, `answers/`, `publish.py`, `site/`, `tools/`, `.github/workflows/`); write-only `docs/context/juice.md` and `open` `tk` tickets routed to owning pods (never edit production code)
- **Last verified commit:** `e69e15d` (2026-12-27)
- **Expert pod:** `expert-juice`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [site.md](site.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [tools.md](tools.md)

## Mental Model

`expert-juice` audits `dad_data` end to end from the visitor's seat (`vote.civictechdc.org` and public APIs) back to raw contracts, assets, and Workers to surface **Tier 1 dark value**: data, corrections, join graphs, or telemetry already computed upstream that stop short of users.
Every wave measures exact live `numerator / denominator` coverage across contracts (`answers/contracts/`, `catalog.json`, `wording.json`, `columns.json`), curated CSVs (`answers/assets/`, `site/src/data/`), dual-mode `site/` surfaces (Express 5 + static `site/src/static/build.ts`), `tools/wait_time_poller/`, and CI workflows.
Verified recoverable gaps become crisp, plain-language User-Value `tk` tickets routed to owning pods with `file:line` evidence and falsifiable acceptance criteria.
Verified false leads and honest ceilings ("the rind") are recorded in `## Prior Decisions & Tradeoffs` so future waves never re-audit settled ground.

## Architecture & Key Anchors

- **Non-survey table corrections seam (0 / 1,231 surfaced):**
  - `site/src/data/table_corrections.csv` (1,139 rows across 6 tables: `medsl-countypres-clean` 918, `purcell-litigation-cases` 141, `irs-990-election-grants-2021-2025` 34, `law-in-force-events` 27, `scotus-shadow-docket-elections` 18, `mart-6-governance-finance-shocks` 1) loaded by `site/src/server/table-corrections.ts:TABLE_CORRECTIONS` and applied in memory only at `site/src/server/ddk-client.ts:loadParquetTable` (`correctTable`).
  - `answers/assets/table_corrections.csv` (92 rows across 4 build-time tables, validated by `answers.py:unused_corrections`) omitted from `site/package.json` asset copy and `site/src/static/sources.ts`.
  - Unwired consumers: `site/src/server/data-library.ts:buildTableDetail`, `site/src/server/data-service.ts:getMethodPayload`, `site/src/client/pages/DataTablePage.tsx:DataTablePage` (previews/downloads raw unpatched Parquet from `dad.spicygov.ai`), and `site/src/client/pages/MethodPage.tsx:MethodPage`.
- **Site search coverage seam (0 / 435+ districts & 0 / 5 non-question topics):**
  - `site/src/server/data-service.ts:getSearchIndex` indexes `states`, `counties`, `vcus`, `findings`, 6 legacy `questions` (`site/src/server/question-pages.ts:buildQuestionOverviews`), `measures`, and `datasets`, omitting `site/src/server/data-service.ts:getDistricts` (pre-built at `site/src/static/build.ts:saveAnswers`) and 5 of 9 topics in `site/src/server/topics.ts:TOPICS` (`polling-places`, `votes`, `money`, `equal-access`, `laws`).
  - Consumed by `site/src/server/search.ts:searchIndex` and `site/src/client/components/SearchResultsView.tsx:SearchResultsView`.
- **Published DDK catalog join relationships seam (0 surfaced):**
  - `publish.py:add_links` and `publish.py:add_tables` emit structured `relationships` (from `catalog.json`) into `catalog.ddk.json`.
  - `site/src/server/catalog.ts:catalogRecords` reads `urn:ddk:lineage:derivations` (`madeFrom`) only, ignoring top-level `relationships` completely; `site/src/server/data-library.ts:buildTableDetail` and `site/src/client/pages/DataTablePage.tsx:DataTablePage` render `madeFrom` only.
- **Live wait-time read-path & portal seam:**
  - `site/src/data/feeds.json` registers 34 feeds (10 `arcgis_feature_layer` `active_window` + 24 `tenex_mapbox_html` `disabled_off_cycle`; 25 `coded_interval_right_censored` + 9 `continuous`; duplicate FIPS `34005` for Burlington County NJ).
  - `site/src/server/data-service.ts:getWaitTimesPayload` reads empty `mockStore` (`site/src/server/sources.ts`, `site/src/static/sources.ts`), drops `wait_measurement_type`, and rewrites duplicate FIPS `34005` labels to `"(first source)"` / `"(second source)"`; `site/src/client/pages/WaitTimesPage.tsx:WaitTimesPage` shows no county portal links or schedule/measurement labels.
  - `tools/wait_time_poller/src/index.ts:runPollTick` writes immutable gzipped NDJSON ticks to R2 and updates D1, while `tools/wait_time_poller/src/index.ts:handleFetchRequest` serves only `GET /health` and secret-gated `POST /canary` with zero public latest-snapshot read path.

## Invariants & Gotchas

- **Measure live files before filing:** Never infer missing descriptions or unrun CI gates from raw contract JSON alone; run `answers.py:contract_columns` to resolve `shared/` definitions and check DDK dependency closures before filing.
- **Rule 2 honesty on downloads vs. site overlays:** Any table patched at load time by `site/src/server/table-corrections.ts:correctTable` differs from the raw Parquet file fetched by browser preview/CSV download on `site/src/client/pages/DataTablePage.tsx` until explained explicitly to visitors.
- **Keep wait-time portal links distinct from raw API URLs:** Never send voters to raw ArcGIS FeatureServer JSON URLs; add explicit human-viewable `portal_url` fields while keeping `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` fail-closed.
- **Deduplicate against live ledger before filing:** Always run `tk ls` and `tk_cluster.py hygiene` (with full repo-relative file paths in tickets) against the shared primary `.tickets/` ledger; never stage `.tickets/` or literal home paths in git.
- **Strict read-only specialist boundary:** `expert-juice` never edits production code, never runs `publish.py --publish`, and never deploys `tools/wait_time_poller/wrangler.jsonc`.

## DI Seams & Test Surface

- **Contract & metadata resolution audit:** `uv run python -c "import answers; ..."` resolves `answers.py:contract_columns` across all 35 `answers/contracts/*.json` plus `shared/`, `columns.json`, `wording.json`, and `plain_words.json` with zero network writes.
- **Site & Worker parity verification (for owning pods implementing tickets):**
  - `cd site && npm run typecheck && npm run test:unit && npm run test:static`
  - `cd tools/wait_time_poller && npm run typecheck && npm test`
- **Brief & ticket hygiene gates:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Column descriptions audit | Mark **RIND** — `0 / 1,167` columns missing descriptions across 35 answer contracts once `shared/` + `columns.json` resolve | Filing a false gap from raw contract JSON before `shared/` resolution | `answers.py:contract_columns` · `columns.json` |
| Internal answer contracts | Mark **RIND** — `checked_answers`, `numbers_by_state`, `values_by_place` intentionally lack `wording.json` entries (validation-only, unpublished) | Adding public wording for unpublished internal contracts | `answers/contracts/checked_answers.json` |
| `survey.yml` transitive quality | Mark **RIND** — DDK `plan_tables` runs quality rules for transitive deps (`survey_changed_values`, `survey_corrections`) during `survey.yml` | Filing a duplicate CI ticket claiming those rules never run | `sources/survey_changed_values.json` · `sources/survey_corrections.json` |
| District Manski bounds & partial-county flags | Mark **RIND** — `mart_8` split-county Manski bounds and `mart_2`/`mart_3` `is_partial_county_reporting` flags are already loaded and surfaced | Duplicating already-shipped UI caveat wiring | `site/src/server/districts.ts:L106-L143` · `site/src/server/data-service.ts:L255-L262` |
| Silver `gold_bridge` & search exact-pinning | Avoid duplicate tickets — already tracked by `seaadd-zhtf`, `sestddd-g3gu`, `sestddd-fthg`, and `sesfdd-mp48` | Re-filing overlapping tickets in shared `.tickets/` ledger | `site/src/server/search.ts:searchIndex` · `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge.py:infer_source_trust` |

## Refactor Backlog

- **P1 (`sej3dd-itpt`, `expert-site`, Tier 1):** Surface all 1,231 primary-source `table_corrections.csv` entries (1,139 site overlay + 92 `answers/assets/table_corrections.csv`) on `/data/:alias` and `/how-we-know`, and warn downloaders when site overlays patch raw Parquet files.
- **P1 (`sej3dd-ewv4`, `expert-site`, Tier 1, linked `sesfdd-mp48`):** Index all 435+ congressional districts and all 9 `TOPICS` (closing the 5 missing non-question topic pages) in `site/src/server/data-service.ts:getSearchIndex` and `site/src/server/search.ts:searchIndex`.
- **P2 (`sej3dd-v2h8`, `expert-site`, Tier 1):** Parse `catalog.ddk.json` `relationships` in `site/src/server/catalog.ts` and render a "Tables that join to this one" panel on `site/src/client/pages/DataTablePage.tsx`.
- **P2 (`sej3dd-86te`, `expert-site`, Tier 1, linked `sej3dd-b6g4`):** Surface `poll_schedule`, `wait_measurement_type`, clear Burlington County NJ feed names (`34005`), and validated county `portal_url` links on `site/src/client/pages/WaitTimesPage.tsx`.
- **P2 (`sej3dd-b6g4`, `expert-silver-tools`, Tier 1, linked `sej3dd-86te`, `sestddd-blpa`, `seeufdd-55az`):** Expose a public, read-only, `ALLOWED_TELEMETRY_KEYS`-projected latest-snapshot read path from `tools/wait_time_poller/src/index.ts` so `vote.civictechdc.org/wait-times` can consume live Election Day telemetry instead of empty `mockStore`.
- **Low / Deferred (Tier 0 CI hygiene):** `.github/workflows/survey.yml` `pull_request.paths` omits transitive inputs `sources/counties.json` and `sources/states.json` (low churn; already covered by weekly cron and `check.yml`).
