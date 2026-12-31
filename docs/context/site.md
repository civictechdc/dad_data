# Dad Site Pod Brief (`docs/context/site.md`)

- **Owned paths:** `site/**` (`site/src/`, `52` `*.test.ts*` files, `site/e2e/`, `site/scripts/`, `site/design/`, `site/public/`, `site/package.json`)
- **Last verified commit:** `dda283db` (2026-12-31)
- **Expert pod:** `expert-site`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md) · [answers.md](answers.md) · [devops-infra.md](devops-infra.md)

## Mental Model

`site/` builds and serves `vote.civictechdc.org` using React 19, TypeScript 5.8, Vite 8, Tailwind v4, Express 5, and `hyparquet` (`hyparquet-compressors`).
The site runs in two modes from the same data core: a live Express 5 server (`dist/server.js`) and a plain-file static export (`site/src/static/build.ts` -> `dist/site/`).
Both modes pull published Parquet catalogs from `dad.spicygov.ai` and copy curated CSVs from `answers/assets/` during `npm run build`.
`site/src/server/data-service.ts` (`2,752L`) is the central loader/query facade building the in-memory `CoreStore` consumed by findings, topic pages, analytics, search index, and static generation.
`site/src/normalize.ts` (`933L`, with `site/src/tenex-text.ts`) and `site/src/data/feeds.json` (`1,550L`) are the **canonical wait-time feed contract** shared with `tools/wait_time_poller` (`expert-silver-tools`), while `site/src/server/wait-times.ts` (`864L`) now consumes the Worker's `GET /latest` snapshot when `WAIT_TIME_POLLER_LATEST_URL` is configured.
`.github/workflows/site.yml` gates `site/**` and every file outside it that the site's tests read (`answers/assets/**`, `answers/contracts/**`, `functions/**`, `catalog.json`, `wording.json`) with `tsc --noEmit`, unit + live tests, Express Playwright E2E, static build/tests, and static Playwright E2E + smoke checks.

## Architecture & Key Anchors

- `site/package.json` — scripts (`dev`, `build`, `build:static`, `typecheck`, `test`, `test:unit`, `test:live`, `test:static`, `test:e2e`, `test:e2e:static`, `test:smoke:static`).
- Server data & analytics layer:
  - `site/src/server/data-service.ts:buildCoreStoreFromTables` & `site/src/server/data-service.ts:withCoreStoreForTest` (`2,752L`) — Parquet column projections, `CoreStore` assembly, and test injection seam.
  - `site/src/server/types.ts` (`962L`) defines responses shared by the server and browser.
  - `site/src/server/auditability.ts:indexAuditability` & `site/src/server/epistemic-signals.ts:possibleExplanations` — election auditability backdrop (`AuditabilityBackdrop.tsx`) and epistemic signal tiers surfaced across state, county, and finding pages.
  - `site/src/server/registry-context.ts:registryLocalContextFacts` (`83L`) — County pages for 2024+ show official 2026 lists as background; only a reported count carries city coverage; Milwaukee's saved date applies only to polling places; equal access omits claims when zero VA localities qualify.
  - `site/src/server/explore.ts:exploreData` (`522L`) — "Chart and compare" ranking, filters, and download; `site/src/server/peers.ts:compareWithSimilar` (`93L`, `fa73911`) — compares mail ballot return shares only among places that mail every voter one (`mailingEveryone`) or among the rest.
  - `site/src/server/findings.ts:buildFindings` (`890L`), `site/src/server/pattern-findings.ts:buildPatternFindings` (`545L`), `site/src/server/finding-parts.ts:FINDING_RULES` (`91L`), `site/src/server/finding-rules.ts:isListed` (`58L`).
  - `site/src/server/place-notes.ts:fixRuleSentence` (`47L`), `site/src/checks-words.ts:checksWords` (`27L`), `site/src/server/state-rules.ts:rulesOfState` (`76L`), `site/src/server/election-kind.ts:isSameKindOfElection`, `site/src/server/paperless.ts:paperlessSeries`, `site/src/server/reporting.ts:buildStateReportingSummary` (`257L`).
  - `site/src/server/survey-series.ts:reportingTrendPanels` & `motorVehiclePanels` (`259L`) + `site/src/client/components/TrendChart.tsx:TrendChart` (`220L`).
  - `site/src/server/topics.ts:ELECTION_RECORD_TABLES` & `site/src/server/data-library.ts:loadCompanionCoverage` (`1c2de11` lists `stage_reconciliation_county` in site checks); `site/src/server/topic-pages.ts:buildTopicCards` (`968L`).
  - `site/src/server/wait-times.ts:summarizeTenexHourlyCheckins` & `site/src/server/wait-times.ts:STANDBY_WAIT_TIMES_SNAPSHOT` (`864L`, `52bf9e4`, `7b8ddf7`, `dd-oddw` closed) — Tenex hourly check-in summarizer plus optional `WAIT_TIME_POLLER_LATEST_URL` HTTPS consumer (strict origin/TLD validation, redirect blocking, bounded timeout & `16 MiB` cap, null-prototype record hardening, `projectTelemetry` PII allowlist projection, Burlington NJ `34005` `feed_id` dual-scale separation, fail-closed standby; `site/src/server/sources.ts` & `site/src/static/sources.ts` parity; `site/src/server/wait-times.test.ts` `992L`).
  - `site/src/server/analytics.ts:MUNICIPALITY_EAVS_STATES` (`986L`), `site/src/server/errata-match.ts:erratumMatchesPlace` (`108L`, zero-import browser-safe leaf), `site/src/server/missing.ts:showCount` (`191L`), `site/src/server/table-corrections-meta.ts:tableCorrectionsForAlias` (`207L`, `2b9c86b`).
  - `site/src/server/search.ts:searchIndex` (`598L`), `site/src/server/search-index.ts:buildSearchIndex` (`87L`), `site/src/client/transport.ts:createStaticTransport` (opt-in `VITE_DDK_LIVE_SEARCH=1` / Express `DDK_LIVE_SEARCH`).
  - `site/src/server/catalog.ts:catalogRecords` & `joinsByTable`; `site/src/server/ddk-client.ts:loadParquetTable` (`475L`) & `site/src/server/parquet-disk-cache.ts:createDiskParquetCache` (`214L`).
  - `site/src/server/core-store.ts:MEASURE_SPECS` (`945L`), `site/src/server/state-rate-math.ts:coverageOf` (`260L`), `site/src/server/offices.ts:addUp` (`330L`), `site/src/server/small-counties.ts:typicalCounty` (`96L`), `site/src/server/turnout.ts:turnoutOn` (`101L`), `site/src/server/show-data.ts:dataBehindState` (`106L`), `site/src/server/drop-boxes.ts:dropBoxesCompared` (`a3bb4d0`).
- Shared poller contract (cross-pod with `tools/wait_time_poller`): `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` & `isForbiddenPiiField` (`933L`), `site/src/data/feeds.json` (`1,550L`).
- Client UI & static exporter: `site/src/client/components/CompareTable.tsx:CompareTable` (`167L`), `site/src/client/components/OffTheList.tsx:OffTheList` (`52L`), `site/src/client/arrow-keys.ts:useArrowKeys` (`22L`), `site/src/client/components/Charts.tsx:BandChart` (`1,294L`), `site/src/client/pages/TopicPage.tsx:TopicPage`, `site/src/static/build.ts:saveAnswers` (`320L`), `site/src/static/past-years.ts:packYears`.
- Corrections & E2E: `site/src/data/table_corrections.csv` (`1,140L`, distinct from `answers/assets/table_corrections.csv`!), `site/e2e/app.e2e.ts`, `site/e2e/smoke.e2e.ts`, `site/e2e/browser.ts`.

## Invariants & Gotchas

- `site/src/server/topic-panels.ts:darkGoldMailPanels` tracks missing returns, counted ballots and rejections separately. A missing county return prevents a statewide total and rejection rate. A missing counted value prevents an estimate of uncounted returns. When a county’s totals conflict, the panel marks the aggregate as inconsistent and links to the reported counts. `site/src/server/wave4a-nonpdf-folding.test.ts` checks all three cases.
- `site/src/server/place-words.ts` writes place-page openings (small-count framing `< 30` ballots, `measureOfCounties` for AK/PR); `site/src/server/unusual-numbers.ts:placesWithUnusual` marks affected measures in Explore, CSVs and county comparisons.
- `site/src/server/doubtful-numbers.ts:mergeDoubtful` combines reviewed notes with published comparisons by year, state, full survey row and question. Only rows with both office ID and code blank describe state totals. `UnusualBox` keeps the filed number and explanation together. The static build uses the same component in `<noscript>` for the opening year. A review never changes a rate.
- **Shared files trigger `tools.yml`:** Any edit to `site/src/normalize.ts` or `site/src/data/feeds.json` impacts `tools/wait_time_poller` — keep `ALLOWED_TELEMETRY_KEYS` strictly positive-allowlist and run poller tests too.
- **Live wait-times consumer fail-closed guards (`52bf9e4`, `7b8ddf7`):** `site/src/server/wait-times.ts` rejects non-HTTPS/reserved-TLD origins (localhost only via DI), blocks redirects, bounds timeout & `16 MiB` response size, uses `Object.create(null)` maps against prototype keys (`__proto__`/`constructor`), preserves Burlington NJ `34005` dual-scale `feed_id` separation, and falls back to `STANDBY_WAIT_TIMES_SNAPSHOT`; `summarizeTenexHourlyCheckins` accepts `time_window_label` + `time_window` and omits peaks when all rows are zero.
- **Two distinct `table_corrections.csv` files & build copy:** `site/src/data/table_corrections.csv` (`1,140L`, `site_overlay`) is site-owned; `answers/assets/table_corrections.csv` (`93L`, `build_applied`) is copied to `dist/data/answers_table_corrections.csv` alongside `corrections.csv`, `doubtful_numbers.csv`, `upstream_errata.csv`, `check_tests.csv`, and `state_files.csv` (`answers/assets/**` triggers `site.yml`).
- **Press kit, essays & dual-mode parity:** `site/src/server/county-press-kit.ts:countyMeasureSource` & `site/src/server/press-kit-integrity.ts:integrityNotices` require published SHA-256 provenance; `topic-essays.ts` keeps vendor payees/totals unpooled, avoids composite rankings in `mail-essay-act1.ts`, applies `site/src/server/k11-suppression.ts:applyK11CureSuppression` for NC counts, and runs `site/src/server/voter-roll-essay-act2.ts:noticeSensitivity` leave-one-state-out checks. Routes added to `src/server.ts`/`api-routes.ts` must keep static parity (`test:e2e:static` & `test:smoke:static`).
- **Findings, offices asked & coverage rules:** Never reuse a finding's title number in its `basis` checks (`site/src/server/finding-parts.ts:countChecks`, `site/src/server/finding-rules.ts:byStrength`); `site/src/data/offices_asked.json` is a fail-closed allowlist; rates enforce `80%` floor + `15%` largest missing county (`site/src/server/state-rate-math.ts:MIN_COVERAGE`, `MAX_MISSING_COUNTY_SHARE`), `site/src/server/held-back.ts:hasExcludedLocalAnswers`, `site/src/server/core-store.ts:BEHIND_WORKER_RATE`, and `-88`/`-77`/`-99` sentinel semantics (`site/src/server/offices.ts:readCounts`, `alwaysApplies`).
- **Ratios, adjusted rates, shared questions, turnout basis & drop boxes:** State ratios sum over paired offices (`site/src/server/core-store.ts:ratioPlaces`, `site/src/server/state-rate-math.ts:workersWithVoters`); adjusted rates (`site/src/server/small-counties.ts:lowEnd`) never stand alone; trends use `site/src/server/survey-series.ts:sameQuestions` (`31` of `42` main); turnout tags `uf_vep` vs `acs_cvap` (`site/src/server/core-store.ts:computeStateMetric`, `site/src/server/turnout.ts:commonBasis`); drop boxes compare pre-Election-Day `C5a` via `site/src/server/drop-boxes.ts:dropBoxesCompared` (`a3bb4d0`).
- **Office comments, row IDs & shared rule parity:** `site/src/server/office-comments.ts:commentsOn` quotes `survey_office_comments` with `isNeeded` client/server filtering; match survey rows on full `site/src/server/offices.ts:officeRow` (`eavs_row_id`); keep `state-rate-math.ts` (`provisionalOutcomes`, `impossibleMail`, `countedAsSent`, `mailRejectionsUnsure`) synchronized with `functions/` (`state-rate-math.test.ts`); mask filed counts via `site/src/server/blanked-numbers.ts:blankedNumbers`; keep visitor copy upstream in `wording.json`/`columns.json`.
- **Pages and downloads give one number:** `site/src/server/one-rule.test.ts` compares every county's rates with the same columns of the published answer tables, apart from marked numbers. Numbers that only traded rows inside one county or state still add up to its right total (`heldInCounty`, `heldInState` in `site/src/server/held-back.ts:heldBackForOffice`).

## DI Seams & Test Surface

- `site/src/server/data-service.ts:withCoreStoreForTest`, `site/src/server/search-index.ts:buildSearchIndex` (`loadDistricts`), `site/src/server/survey-series.ts:motorVehiclePanels`, `site/src/server/wait-times.ts:WaitTimesSnapshotLoader` / `FetchLatestWaitTimesOptions`, and `site/src/server/ddk-client.ts:configureDdkClientForTest` inject fakes without monkey-patching globals.
- Opt-in `DAD_PARQUET_CACHE_DIR` caches SHA-256-verified immutable Parquet bytes across `test:live` and `build:static` processes (off by default).
- Tests (`site/package.json`): `42` `test:unit` files + `9` `test:live` files + `1` `test:static` file (`52` `*.test.ts*` in `site/src/`).
- Full CI parity: `cd site && npm run typecheck && npm test && npm run build && npm start & npm run test:e2e` and `(export SITE_URL=https://vote.civictechdc.org && npm run build:static && npm run test:static)` (+ Playwright static E2E/smoke).

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Serving architecture | Static-first export + Express 5 parity | Server-only rendering — higher cost and failure risk on Election Night traffic spikes | `site/src/static/build.ts:saveAnswers` · [TRADEOFFS.md](TRADEOFFS.md) §9 |
| Shared poller contract | `site/` owns `normalize.ts` & `feeds.json` | Forked copies in `tools/wait_time_poller` — causes PII-allowlist drift between edge and site | `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` · [TRADEOFFS.md](TRADEOFFS.md) §2 |
| Hidden state rates | 80% floor + 15% largest missing county | A 50% floor — showed rates that one large silent county could overturn | `site/src/server/state-rate-math.ts:isEnough` |
| Turnout where UF's ballots are unusable (VA 2022) | The survey's ballots over UF's eligible citizens | Voting-age citizens — read as the same measure while dividing by more people | `site/src/server/turnout.ts:turnoutOn` |
| JS toolchain | Bun lockfile (`site/bun.lock`) + Node 22 `npm run` / `tsx` | Mixing unlocked `npm install` — breaks CI reproducibility with `bun install --frozen-lockfile` | `site/package.json` |

## Refactor Backlog

- **God-file no-growth ratchets:** `site/src/server/data-service.ts` (`2,752L`) and `site/src/client/components/Charts.tsx` (`1,294L`). Watch near-cap files including `site/src/server/types.ts` (`962L`), `site/src/server/wait-times.test.ts` (`992L`), `analytics.ts` (`986L`), `topic-pages.ts` (`968L`), `core-store.ts` (`945L`), `normalize.ts` (`933L`).
- **Static search chunk weight:** Move `MEASURE_SPECS` out of `site/src/server/core-store.ts` into a leaf module so static `search.ts` bundles do not transitively pull `held-back.ts`.
- **Wave 4C follow-up (`dd-gi9y`):** Once Wave 4C publishes `federated_cisa_dotgov_coverage`, `federated_openstates_summary`, and citation tables, render CISA `.gov` scope-framed domain registration coverage and OpenStates legislator context on county/state pages.
- **Playwright local setup DX:** Keep E2E runnable with clear missing-`PLAYWRIGHT_MODULE_PATH` messaging outside CI.
