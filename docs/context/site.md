# Dad Site Pod Brief (`docs/context/site.md`)

- **Owned paths:** `site/**` (184 files / 95,898 LOC in `site/src/`, 36 test files, `site/e2e/`, `site/scripts/`, `site/design/`, `site/public/`, `site/package.json`)
- **Last verified commit:** `7d5f15d` (2026-12-29)
- **Expert pod:** `expert-site`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md) · [answers.md](answers.md) · [devops-infra.md](devops-infra.md)

## Mental Model

`site/` builds and serves `vote.civictechdc.org` using React 19, TypeScript 5.8, Vite 8, Tailwind v4, Express 5, and `hyparquet` (`hyparquet-compressors`).
The site runs in two modes from the same data core: a live Express 5 server (`dist/server.js`) and a plain-file static export (`site/src/static/build.ts` -> `dist/site/`).
Both modes pull published Parquet catalogs from `dad.spicygov.ai` and copy curated CSVs from `answers/assets/` during `npm run build`.
`site/src/server/data-service.ts` (2,932L) is the central loader/query facade building the in-memory `CoreStore` consumed by findings, topic pages, analytics, search index, and static generation.
`site/src/normalize.ts` (933L, with `site/src/tenex-text.ts`) and `site/src/data/feeds.json` (1,550L) are the **canonical wait-time feed contract** shared with `tools/wait_time_poller` (`expert-silver-tools`).
`.github/workflows/site.yml` gates `site/**` and `answers/assets/**` with `tsc --noEmit`, unit + live tests, Express Playwright E2E, static build/tests, and static Playwright E2E + smoke checks.

## Architecture & Key Anchors

- `site/package.json` — scripts (`dev`, `build`, `build:static`, `typecheck`, `test`, `test:unit`, `test:live`, `test:static`, `test:e2e`, `test:e2e:static`, `test:smoke:static`).
- Server data & analytics layer:
  - `site/src/server/data-service.ts:buildCoreStoreFromTables` & `site/src/server/data-service.ts:withCoreStoreForTest` (2,932L) — Parquet column projections, `CoreStore` assembly, and test injection seam.
  - `site/src/server/explore.ts:exploreData` (517L) — the "Chart and compare" ranking, its filters and its download; `site/src/server/peers.ts:compareWithSimilar` (71L) — the one comparison of a place with others like it.
  - `site/src/server/findings.ts:buildFindings` (1,278L) — the findings; their cut-offs are in `site/src/server/finding-parts.ts:FINDING_RULES` (62L).
  - `site/src/server/reporting.ts:buildStateReportingSummary` (250L) — each state's reporting score and the finding about the lowest ones. Its check on the election before needs both scores of a state, for more than half of the states listed.
  - `site/src/server/survey-series.ts:reportingTrendPanels` & `site/src/server/survey-series.ts:motorVehiclePanels` (259L) — the two charts that follow the survey over years in which it asked different questions, drawn by `site/src/client/components/TrendChart.tsx:TrendChart` (220L). Its years are buttons, read out above the chart, and a table below holds every number.
  - `site/src/server/topic-pages.ts:buildTopicCards` (909L) — topic cards, state reporting bars, and plain-language labels.
  - `site/src/server/analytics.ts:MUNICIPALITY_EAVS_STATES` (967L) — New England / county+board EAVS geography definitions, `expandSearchQuery` jargon translation, analytical helpers, and `erratumMatchesPlace` re-export.
  - `site/src/server/errata-match.ts:erratumMatchesPlace` & `site/src/server/errata-match.ts:MEASURE_ERRATA_PATTERNS` (105L) — pure browser-safe measure/year/place errata matching across all `MEASURE_SPECS` and `RATES` keys, including `fwab_*` and UOCAVA-only `turnout_uocava` columns.
  - `site/src/server/missing.ts:showCount` & `site/src/server/missing.ts:countMissingReason` (185L) — sentinel-aware count/metric display labels (`Does not apply`, `Not available`, inconsistent filed precedence) and policy-driven non-registration inference shared across state, county, and town pages.
  - `site/src/server/table-corrections-meta.ts:tableCorrectionsForAlias` & `site/src/server/table-corrections-meta.ts:allTableCorrectionSummaries` (207L) — dual-source (`site_overlay`, `build_applied`, raw-source `applied_downstream`) primary-source table-correction metadata surfaced on `/data/:alias` and `/how-we-know`.
  - `site/src/server/search.ts:searchIndex` & `site/src/server/search.ts:parseDistrictQuery` (577L) — pure browser-safe Stage-0 exact-pinned search across states, congressional districts, counties/FIPS, VCUs, all 9 topics (deduped against `leadQuestion`), findings, questions, measures, datasets, and underscore-normalized EAVS jargon queries.
  - `site/src/server/search-index.ts:buildSearchIndex` (81L) — server-side `/api/search-index` builder (injectable `loadDistricts` seam) populating 435+ districts and all 9 `TOPICS` for Express and static builds.
  - `site/src/server/ddk-client.ts:loadParquetTable` & `site/src/server/ddk-client.ts:configureDdkClientForTest` (475L) — DDK manifest/Parquet loader with strict SHA-256 verification, per-URL in-flight download deduplication, opt-in `DAD_PARQUET_CACHE_DIR` disk cache, and test DI seam.
  - `site/src/server/parquet-disk-cache.ts:createDiskParquetCache` & `site/src/server/parquet-disk-cache.ts:verifySha256Hex` (214L) — Node-only content-addressed Parquet byte cache (atomic `wx` temp-file rename, `O_NOFOLLOW` + `realpath` release-dir symlink containment, strict release/SHA-256 path guards, bounded mtime eviction).
  - `site/src/server/core-store.ts:MEASURE_SPECS` (962L) — typed measure specs and county-year store records.
  - `site/src/server/state-rate-math.ts:coverageOf` & `site/src/server/state-rate-math.ts:weightedRatio` (239L) — pure arithmetic and every coverage threshold behind a rate; `site/src/server/offices.ts:addUp` (328L) adds up survey offices with it.
  - `site/src/server/small-counties.ts:typicalCounty` (96L) — empirical Bayes rates that keep small counties from leading a ranking by chance; `site/src/client/components/AdjustedRate.tsx:AdjustedRate` (149L) draws them.
  - `site/src/server/turnout.ts:turnoutOn` & `site/src/server/turnout.ts:commonBasis` (101L) — a state's turnout, tagged with the people it divides by, and the one basis for numbers set side by side.
  - `site/src/server/show-data.ts:dataBehindState` (102L) — the lines that "Show the numbers" lists behind a place's number: the formula, both removal rates, the `-99`/`-88` shares, IQR.
- Shared poller contract (cross-pod with `tools/wait_time_poller`):
  - `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` & `site/src/normalize.ts:isForbiddenPiiField` (933L).
  - `site/src/data/feeds.json` (1,550L) — live ArcGIS and Tenex polling-place feed registry.
- Client UI & static exporter:
  - `site/src/client/components/CompareTable.tsx:CompareTable` & `site/src/client/components/CompareTable.tsx:onOneBasis` (167L) — the comparison of up to four places, with one turnout for all of them.
  - `site/src/client/arrow-keys.ts:useArrowKeys` (22L) — arrow keys, Home and End for every row of buttons that picks one thing.
  - `site/src/client/components/Charts.tsx:BandChart` (1,295L) — chart primitives (`BandChart`, `BeforeAfterChart`, partial-coverage labels).
  - `site/src/client/pages/TopicPage.tsx:TopicPage` (746L) — topic and question page view.
  - `site/src/static/build.ts:saveAnswers` (281L) — static HTML/JSON/Parquet asset writer using `SITE_URL`.
- Corrections & E2E: `site/src/data/table_corrections.csv` (1,140L, distinct from `answers/assets/table_corrections.csv`!), `site/e2e/app.e2e.ts` (564L), `site/e2e/smoke.e2e.ts` (191L), `site/e2e/browser.ts` (161L).

## Invariants & Gotchas

- **Shared files trigger `tools.yml`:** Any edit to `site/src/normalize.ts` or `site/src/data/feeds.json` impacts `tools/wait_time_poller` — keep `ALLOWED_TELEMETRY_KEYS` strictly positive-allowlist and run poller tests too.
- **Two distinct `table_corrections.csv` files:** `site/src/data/table_corrections.csv` (1,140L, `site_overlay`) is site-owned; `answers/assets/table_corrections.csv` (93L, `build_applied`) is owned by `expert-quality-publish` and copied to `dist/data/answers_table_corrections.csv` (never overwriting `dist/data/table_corrections.csv`).
- **Build-time asset copy:** `npm run build` copies `corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, `state_files.csv`, and `table_corrections.csv` (as `answers_table_corrections.csv`) from `../answers/assets/` into `dist/data/`. Changes to `answers/assets/**` trigger `site.yml`.
- **Dual-mode parity:** Routes/APIs added to `src/server.ts` or `src/server/api-routes.ts` must also work in `src/static/build.ts` (or be explicitly server-only with clean fallbacks), verified by `test:e2e:static` and `test:smoke:static`.
- **Test env nuance:** `npm test` splits into `test:unit` (pure) and `test:live` (contracts/reconciliation/findings); Playwright E2E reads `PLAYWRIGHT_MODULE_PATH` and `E2E_STATIC=1` / `E2E_BASE_URL`.
- **One coverage rule:** a rate needs offices with 80% of the voters (`site/src/server/state-rate-math.ts:MIN_COVERAGE`), and a state also none missing that holds over 15% of them (`site/src/server/state-rate-math.ts:MAX_MISSING_COUNTY_SHARE`), except where one row covers the whole state. Such a row speaks for its own state only, so the country's coverage counts what the others left out. A state notes its coverage below 85% and a county below 95%; above that the page says nothing.
- **One list of causes:** `site/src/server/core-store.ts:BEHIND_WORKER_RATE` names the counts that spoil the voters per poll worker. A county loses its number by this list, and the state's box explains it by the same one, so every rate called inconsistent has a reason (`site/src/server/held-back.test.ts`).
- **A state's ratio is a sum over a sum:** voters per poll worker and spending per voter add up only counties (or towns) that gave both numbers (`site/src/server/core-store.ts:ratioPlaces`). Voters per poll worker divides by the workers of the offices that also said how many people voted in person, on Election Day and early (`site/src/server/state-rate-math.ts:workersWithVoters`), not by all workers. A blank for either way is none only with `-88` or `-77`, as in `answers/tables/in_person_voters.sql`. So `site/src/server/data-service.ts` works this out before it marks Election Day as not applying in all-mail states. The middle county appears only as a spread.
- **An adjusted rate never stands alone:** in "Chart and compare", counties rank by a rate adjusted for their size (`sortBy=value`), or by the raw one (`sortBy=raw`). The raw rate and its two counts always show next to it. It is an estimate, never a correction, and place pages, totals and state rates don't use it. A finding also needs the low end of its adjusted rate above nine in ten similar counties (`site/src/server/small-counties.ts:lowEnd`). `functions/prior_weight` and `functions/adjusted_rate` are the same rules in SQL, and `site/src/server/small-counties.test.ts` runs their cases.
- **Years are compared on the same questions:** the reporting score counts 42 main questions, and only 31 of them were in every survey since 2020, so its own line falls when a survey gets longer. A line or a "fell below" uses `site/src/server/survey-series.ts:sameQuestions`. Registrations through motor vehicle offices include automatic ones in every year, because only 2024 asked for those apart. Both read answer tables that no release has yet. Until then the charts stay away, and the finding says that later surveys have more questions. A state without a score on the shared questions gets no comparison (`site/src/server/reporting.ts:buildMissingFinding`), never one with its whole score, and its line never depends on another state's rows. The typical line has the same states in every year, and needs half of them. Questions first asked in different surveys are open dots that no line joins.
- **Every turnout says whose it is:** `denominatorBasis` is `uf_vep` (eligible citizens, UF Election Lab) or `acs_cvap` (voting-age citizens, Census Bureau), and for one state the two can be five points apart. `site/src/server/core-store.ts:computeStateMetric` gives the first unless a caller asks for the other, so forgetting to ask gives a blank and never a blend. A map, ranking or median takes its numbers from `site/src/server/core-store.ts:metricsByState`, and a line over years its basis from `site/src/server/turnout.ts:commonBasis`. Only a place's own page falls back to voting-age citizens (today: Puerto Rico), says so, and compares with other states' rates of the same kind. The compare page puts all its states on one basis (`turnouts` in the place's answer holds both). A state without that rate gets a blank with no rank to sort by. `site/src/server/turnout.ts:readTurnoutKpis` still reads answers saved before the rate got its new name. Those had either kind and didn't say which, so the page says so too (`site/src/server/turnout.ts:EITHER_BASIS`).
- **A code is not a blank:** the survey table keeps numbers only, so `site/src/server/offices.ts:readCounts` takes the reason for an empty one from `survey_answer_codes`: `-88` and `-77` leave the office out of the coverage, `-99` is "not available". Until a release has that table, such offices count as blank.
- **A survey row goes by its whole id:** two rows can have the same code and name, and only the number at the end of `eavs_row_id` tells them apart. Match on `site/src/server/offices.ts:officeRow`, or a code lands on another office.
- **A number that is known to be wrong isn't used anywhere:** `site/src/server/offices.ts:heldIn` asks for every count that a line uses, so the check with active voters in "Show the numbers" goes away with a wrong count of them.
- **Some rules have two homes:** the site adds up offices itself, so it needs the rules by which the answer tables leave one out, or it puts back what they left out. `site/src/server/state-rate-math.ts` has `provisionalOutcomes` (EAC Appendix D) and `impossibleMail`, `countedAsSent` and `mailRejectionsUnsure` (mail counts that contradict each other), and `functions/` has each under the same name. `site/src/server/state-rate-math.test.ts` runs the functions' own cases on the site's copies, so change both together. Code that divides a county's mail counts itself leaves out a county where any office's `mail_return_rate` or `mail_rejection_rate` was refused, as `site/src/server/topic-essays.ts:buildTopicMailEssayInput` does. The county's own rate isn't enough to ask: it stays if the refused offices are small. The reasons for rejection (`mailRejLate` to `mailRejReasons`) are known for the whole county only, so `site/src/server/data-service.ts` drops them where one office's mail counts contradict each other.
- **The survey table has every number as filed:** the answer tables leave out what `answers/assets/corrections.csv` blanks, but the site's copy of the survey doesn't. A page that reads it for more than an office's own counts asks `site/src/server/blanked-numbers.ts:blankedNumbers` (32L), as `site/src/server/mail-reasons.ts` does.
- **Copy lives upstream:** Table/column descriptions come from the published catalog (`wording.json` / `columns.json` in `expert-answers`), not hardcoded duplicates in `site/`.

## DI Seams & Test Surface

- `site/src/server/data-service.ts:withCoreStoreForTest` injects synthetic `CoreStore` inputs without hitting network Parquet downloads; `site/src/server/search-index.ts:buildSearchIndex` injects `loadDistricts` for offline search-index tests, and `site/src/server/survey-series.ts:motorVehiclePanels` its table; `site/src/server/ddk-client.ts:configureDdkClientForTest` injects `fetchFn`, `nowFn`, `diskCache`, and `retryWaitsMs` without monkey-patching globals.
- Opt-in `DAD_PARQUET_CACHE_DIR` caches SHA-256-verified immutable Parquet bytes across `test:live` and `build:static` processes (disabled by default; zero disk writes when unset).
- Pure tests (`npm run typecheck && npm run test:unit`) run fast with `tsx --test` (27 files listed in `site/package.json`).
- Live/contract tests (`npm run test:live`, 8 files) + static test (`npm run test:static`, 1 file).
- Full CI parity: `cd site && npm run typecheck && npm test && npm run build && npm start & npm run test:e2e` and `SITE_URL=https://vote.civictechdc.org npm run build:static && npm run test:static` (+ static E2E/smoke with Playwright).

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Serving architecture | Static-first export + Express 5 parity | Server-only rendering — higher cost and failure risk on Election Night traffic spikes | `site/src/static/build.ts:saveAnswers` · [TRADEOFFS.md](TRADEOFFS.md) §9 |
| Shared poller contract | `site/` owns `normalize.ts` & `feeds.json` | Forked copies in `tools/wait_time_poller` — causes PII-allowlist drift between edge and site | `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` · [TRADEOFFS.md](TRADEOFFS.md) §2 |
| Hidden state rates | 80% floor + 15% largest missing county | A 50% floor — showed rates that one large silent county could overturn | `site/src/server/state-rate-math.ts:isEnough` |
| Turnout where UF's ballots are unusable (Virginia 2022) | The survey's ballots over UF's eligible citizens | The rate of voting-age citizens — it read as the same measure but divides by more people | `site/src/server/turnout.ts:turnoutOn` |
| JS toolchain | Bun lockfile (`site/bun.lock`) + Node 22 `npm run` / `tsx` | Mixing unlocked `npm install` — breaks CI reproducibility with `bun install --frozen-lockfile` | `site/package.json` |

## Refactor Backlog

- **God-file seam splits:** `site/src/server/data-service.ts` (2,932L, down from 3,422L after extracting `search-index.ts`, `explore.ts`, `peers.ts` and `site/src/server/missing.ts:shownTotals`) is the top split candidate (Parquet column definitions vs. store builder vs. query facade). Also watch `findings.ts` (1,278L, down from 1,513L) and `Charts.tsx` (1,295L) under a no-growth ratchet (`analytics.ts` stays below 1,000L at 967L, `normalize.ts` at 933L).
- **Ways people voted:** `site/src/server/topic-pages.ts:waysPeopleVoted` reads the survey table too, and still uses offices with a way of voting that `corrections.csv` blanks (106 in 2024, with 1.3% of the ballots). Ask `blankedNumbers` there as well.
- **After the next release:** list `transparency-trend-state`, `continuity-series-state` and `survey-answer-codes` in `site/src/server/topics.ts:DATA_LIBRARY_THEMES`. The live test refuses names that no release has.
- **Static search chunk weight:** Move `MEASURE_SPECS` out of `site/src/server/core-store.ts` into a leaf module so static `search.ts` bundles do not transitively pull `held-back.ts`.
- **Playwright local setup DX:** Keep E2E runnable with clear missing-`PLAYWRIGHT_MODULE_PATH` messaging when developers run outside CI.
