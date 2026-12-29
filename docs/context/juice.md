# Unwired Surface & Juice Audit Brief (`docs/context/juice.md`)

- **Owned paths:** Read-only across `dad_data` (`sources/`, `answers/`, `publish.py`, `site/`, `tools/`, `.github/workflows/`); write-only `docs/context/juice.md` and `open` `tk` tickets routed to owning pods (never edit production code)
- **Last verified commit:** `4e3222c` (2026-12-28)
- **Expert pod:** `expert-juice`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [site.md](site.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [tools.md](tools.md)

## Mental Model

`expert-juice` audits `dad_data` end to end from the visitor's seat (`vote.civictechdc.org` and public APIs) back to raw contracts, assets, Silver rollups, and Workers to surface **Tier 1 dark value** and [`docs/DESIGN_GUIDELINES.md`](../DESIGN_GUIDELINES.md) regressions on newly shipped surfaces.
Every wave measures exact live `numerator / denominator` coverage across contracts (`sources/`, `answers/contracts/`, `catalog.json`, `wording.json`, `columns.json`), curated CSVs (`answers/assets/`, `site/src/data/`), dual-mode `site/` surfaces (Express 5 + static `site/src/static/build.ts`), Silver-to-Gold CLIs, and `tools/wait_time_poller/`.
Verified recoverable gaps become crisp, plain-language User-Value `tk` tickets routed to owning pods with `file:line` evidence and falsifiable acceptance criteria.
Verified false leads, shipped closures, and honest ceilings ("the rind") are recorded in `## Prior Decisions & Tradeoffs` so future waves never re-audit settled ground.

## Architecture & Key Anchors

- **Phase-2 Press Kit / Broadsheet / Essay / Vendor Ledger seam (`0913898`; partially wired + `DESIGN_GUIDELINES.md` regressions):**
  - `site/src/client/pages/CountyPage.tsx:CountyPage` mounts `site/src/client/components/CountyPressKit.tsx:CountyPressKitDrawer` with hardcoded `datasetAlias: 'county-rates'` (`0` occurrences in `answers/contracts/`), `datasetSha256: null`, and no `activeReleaseId`, despite `site/src/server/catalog.ts:DdkCatalogState` holding live `activeReleaseId` and `tableMap` SHA-256 digests.
  - `site/src/client/pages/DistrictPage.tsx:DistrictPage` mounts `site/src/client/components/CountyBroadsheet.tsx:CountyBroadsheet` without passing `counties` (`data.counties` already loaded), leaving `'Local election offices here'` unrendered.
  - Unmounted `0 / 4` live routes: `site/src/client/components/MailVoterRollEssay.tsx:MailVoterRollEssay` (`534L`, backed by `site/src/server/mail-roll-essay.ts`, `site/src/server/mail-essay-act1.ts`, `site/src/server/voter-roll-essay-act2.ts`, `site/src/server/k11-suppression.ts`) and `site/src/client/components/CountyPressKit.tsx:VendorLedger` (`site/src/server/county-press-kit.ts:buildVendorLedger`, `buildGrantEntityLinks`, `buildCourtCaseUrl`) are imported only by unit tests, leaving `1,996L` of production UI/logic off `/topics/mail-voting`, `/topics/voter-rolls`, `/topics/money`, and `/places/zip`.
  - `DESIGN_GUIDELINES.md` §3.4 / §4 gaps: `CountyPressKitDrawer` omits `overscroll-contain` and initial focus management; both Press Kit and Vendor Ledger tables omit `<caption>` and `<th scope="col">`; `CountyBroadsheet` uses `aria-controls` on `<article>` without `role="tabpanel"` and inline mobile links `< 44px`; Act 2 SVG slopegraph lacks a captioned `"Show the numbers"` data table.
- **DDK `search-graph-v2` static & UI seam (`976176b` + `51fa483`; `0 / 12` static, `0 / 13` resolve/graph UI):**
  - `site/src/server/ddk-search-client.ts:createDdkSearchClient` (`904L`; 12 `EAVS_ROW_SEARCH_TABLES`, 13 `EAVS_EXACT_KEY_TABLES`, `graphNeighbors`) is wired into `site/src/server/api-routes.ts:handleApi` (`/api/ddk/search`, `/api/ddk/resolve`, `/api/ddk/graph`, `/api/search`), yet `site/src/client/transport.ts:fetchJson` short-circuits static `/api/search` before `searchWithFallback` and `site/src/server/ddk-search-client.ts:isLiveDdkSearchEnabled` reads only `process.env.DDK_LIVE_SEARCH`.
  - `0` client callers invoke `/api/ddk/resolve` or `/api/ddk/graph`; `site/src/client/components/SearchResultsView.tsx:SearchResultsView` renders `liveRows` `"Source record"` links without the `↗` cue or `>= 44px` touch target (`DESIGN_GUIDELINES.md` §1.4 / §4).
- **Table corrections discoverability (`bbc1b89` + `2e49ce9` shipped `/data/:alias` & `/how-we-know`):**
  - `site/src/server/table-corrections-meta.ts:tableCorrectionsForAlias` and `allTableCorrectionSummaries` now surface all `1,231` entries on `site/src/client/pages/DataTablePage.tsx:DataTablePage` and `site/src/client/pages/MethodPage.tsx:MethodPage` with explicit download honesty, but `site/src/server/data-library.ts:buildDataLibrary` and `site/src/client/pages/DataLibraryPage.tsx:DataLibraryPage` expose no correction cue on `/data`.
- **Tier-C Silver-to-Gold mirror rollups & 2026 registry seams (open from Wave 2):**
  - `0 / 4` Tier-C rollups (`tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:TABLE_SPECS`, `0 / 78` `read.py:PRIVATE` hits, exact `read.py:MIRROR_KEY_RE` parity) wired into `sources/`, `answers/`, or `site/`.
  - `sources/voting_places_2026.json` (`26` feeds incl. Milwaukee `97f9619`) + `answers/tables/registry_sites.sql` populate 6 `registry_*` cols (`414` counties, `Year >= 2024`), while `site/src/server/data-service.ts:buildCoreStoreFromTables` projects `2 / 6` metadata flags only (`0 / 4` counts), retains phantom `'25025': 'Boston'` in `site/src/server/analytics.ts:KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS`, and stamps year-blind warnings.
  - `catalog_links.py:add_links` catalog `relationships` remain ignored by `site/src/server/catalog.ts:catalogRecords`; `tools/wait_time_poller/src/index.ts:handleFetchRequest` still lacks a public latest-snapshot read path for `site/src/client/pages/WaitTimesPage.tsx:WaitTimesPage`.

## Invariants & Gotchas

- **Respect sister-branch exclusions & zero hardcoding:** Never propose hardcoded state/table lists or monkey-patched tests (`docs/CODE_STYLE.md`); coordinate `data-service.ts`/`types.ts` edits around `feat/b5-dad-council` while keeping disjoint `site/src/client/` slices independent.
- **Measure live files & check `DESIGN_GUIDELINES.md` directly:** Verify `read.py:PRIVATE`, catalog aliases (`tableMap`), `<caption>`/`scope="col"`, `overscroll-contain`, `↗` external cues, `>= 44px` tap targets, and calm baselines (no green badges on healthy rows) directly on live files.
- **Rule 2 honesty on receipts, snapshots, partial feeds & overlays:** Press Kit receipts must cite real catalog aliases and SHA-256 digests (never fabricated `'county-rates'`); 2026 registry counts must carry Milwaukee/Cambridge/Detroit caveats alongside rendered numbers; `site_overlay` downloads must keep warning downloaders.
- **Preserve Silver-to-Gold & `k >= 11` fail-closed invariants downstream:** Keep `trust_lane` separation, `reconciliation_grade` rate masking, and `k >= 11` 2D suppression intact without coercing suppressed nulls to `0`.
- **Deduplicate & check ticket hygiene before handoff:** Run `tk ls`, `tk_cluster.py search --status all`, and `tk_cluster.py hygiene` (full repo-relative paths, zero bare filenames) against shared `.tickets/`; never stage `.tickets/` or literal home paths in git.
- **Strict read-only specialist boundary:** `expert-juice` never edits production code, never runs `publish.py --publish`, and never deploys `tools/wait_time_poller/wrangler.jsonc`.

## DI Seams & Test Surface

- **Schema, wiring & design-guideline audit (zero network writes):** `python3 -S -B` / `rg` sweeps across `site/src/`, `sources/*.json`, `answers/contracts/*.json`, `read.py:PRIVATE`, and `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:TABLE_SPECS`.
- **Site & Worker parity verification (for owning pods implementing tickets):**
  - `cd site && npm run typecheck && npm run test:unit && npm run test:static`
  - `cd tools/wait_time_poller && npm run typecheck && npm test`
  - `uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json && uv run python answers.py --allow-missing`
- **Brief & ticket hygiene gates:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Wave 1–3 shipped closures | Prune from active backlog — `sej3dd-ewv4` (search districts + 9 topics), `sej3dd-itpt` (1,231 `table_corrections` on `/data/:alias` & `/how-we-know`), and `sejw8dd-0hu0` (`showCount` `-88`/`-99` sentinels, data-driven without hardcoded `'ND'`) shipped in Wave 2–3 | Keeping closed work in active backlog | `site/src/server/table-corrections-meta.ts:tableCorrectionsForAlias` · `site/src/server/missing.ts:showCount` |
| `table_corrections` Wave 3 badges & wording | Mark **RIND** on `/data/:alias` & `/how-we-know` — calm neutral `--paper-sunk` badges, `sha256:` hashes hidden behind `(verified prior value)`, zero red/green cues, and honest raw-vs-derived notices verified compliant with `DESIGN_GUIDELINES.md` | Filing noise over already-clean Wave 3 correction badges | `site/src/client/pages/DataTablePage.tsx:DataTablePage` · `site/src/client/pages/MethodPage.tsx:MethodPage` |
| Column descriptions, `568cb67` `MIN_COVERAGE`, `check_tests`, `77f30bb` | Mark **RIND** — `0 / 1,167` missing descriptions after `shared/` resolution; `MIN_COVERAGE` (`80%` since `dd-ilkm`, then `50%`) & `countStates(reporting)` wired dynamically; `check_tests.csv` 9 rows are progressive real-survey runs (`32 -> 39/50`); `survey_totals.sql` is internal | Re-auditing settled Wave 1–2 false leads | `answers.py:contract_columns` · `site/src/server/state-rate-math.ts:MIN_COVERAGE` · `answers/assets/check_tests.csv` |
| District Manski bounds & `0913898` zero-unit guard | Mark **RIND** — `mart_8` split-county Manski bounds and zero-unit `[0, 1]` clamps are wired cleanly | Duplicating already-shipped district caveat wiring | `site/src/server/districts.ts:buildDistrictDetail` · `answers/tables/district_rates.sql` |

## Refactor Backlog

- **P1 (`sejw8dd-dm4m`, `expert-site`, Tier 1, linked `dd-fiqc`):** Wire real `activeReleaseId` + catalog table alias/SHA-256 into `CountyPressKitDrawer` (replacing phantom `'county-rates'`), pass `data.counties` into `CountyBroadsheet` on `DistrictPage`, and fix `DESIGN_GUIDELINES.md` dialog/table/touch/tabpanel regressions.
- **P1 (`sejw8dd-y8hi`, `expert-site`, Tier 1, linked `dd-nw0l`, `dd-fiqc`, `seh0dd-ys4h`):** Mount `MailEssayAct1`, `EricEssayAct2`, and `VendorLedger` (`1,996L` shipped in `0913898`) onto `/topics/mail-voting`, `/topics/voter-rolls`, `/topics/money`, and `/places/zip`, add Act 2 slopegraph table parity, and surface calm table-correction cues on `/data` (`DataLibraryPage`).
- **P2 (`sejw8dd-k5v1`, `expert-site`, Tier 1, linked `sej3dd-v2h8`):** Enable opt-in static-build support for `ddk-search-graph-v2` in `site/src/client/transport.ts`, expose bounded live-record / graph exploration UI, and add `↗` + `>= 44px` touch target to `SearchResultsView` external links.
- **P1 (`sejw8dd-xjvw`, `expert-ingestion`, Tier 1, linked `seaadd-zhtf`, blocks `sejw8dd-uf9j`):** Register the 4 SHA-256-pinned Tier-C Silver-to-Gold R2 mirror Parquets from `build_silver_gold_rollups.py` as ODCS source contracts in `sources/` and `project.ddk.json`.
- **P1 (`sejw8dd-uf9j`, `expert-answers`, Tier 1, depends on `sejw8dd-xjvw`, linked `seaadd-zhtf`):** Wire the 4 Tier-C Silver-to-Gold rollups into `answers/sources.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `wording.json`, and `columns.json`.
- **P1 (`sejw8dd-dkvr`, `expert-site`, Tier 1):** Surface 2026 `registry_*` counts (`414` counties, incl. Milwaukee `97f9619`) on `CountyPage` & topic pages, drop phantom `'25025': 'Boston'`, and gate partial-county warnings strictly to `Year >= 2024`.
- **P2 (`sej3dd-v2h8`, `expert-site`, Tier 1):** Parse `catalog.ddk.json` `relationships` in `site/src/server/catalog.ts` and render a "Tables that join to this one" panel on `site/src/client/pages/DataTablePage.tsx`.
- **P2 (`sej3dd-86te`, `expert-site`, Tier 1, linked `sej3dd-b6g4`):** Surface `poll_schedule`, `wait_measurement_type`, Burlington NJ feed names (`34005`), and county `portal_url` links on `site/src/client/pages/WaitTimesPage.tsx`.
- **P2 (`sej3dd-b6g4`, `expert-silver-tools`, Tier 1, linked `sej3dd-86te`, `sestddd-blpa`, `seeufdd-55az`):** Expose a public, read-only, `ALLOWED_TELEMETRY_KEYS`-projected latest-snapshot read path from `tools/wait_time_poller/src/index.ts`.
