# Unwired Surface & Juice Audit Brief (`docs/context/juice.md`)

- **Owned paths:** Read-only across `dad_data` (`sources/`, `answers/`, `publish.py`, `site/`, `tools/`, `.github/workflows/`); write-only `docs/context/juice.md` and `open` `tk` tickets routed to owning pods (never edit production code)
- **Last verified commit:** `bbbd69b` (2026-12-28)
- **Expert pod:** `expert-juice`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [site.md](site.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [tools.md](tools.md)

## Mental Model

`expert-juice` audits `dad_data` end to end from the visitor's seat (`vote.civictechdc.org` and public APIs) back to raw contracts, assets, Silver rollups, and Workers to surface **Tier 1 dark value**: data, corrections, join graphs, or provenance already computed upstream that stop short of users.
Every wave measures exact live `numerator / denominator` coverage across contracts (`sources/`, `answers/contracts/`, `catalog.json`, `wording.json`, `columns.json`), curated CSVs (`answers/assets/`, `site/src/data/`), dual-mode `site/` surfaces (Express 5 + static `site/src/static/build.ts`), Silver-to-Gold CLIs, and `tools/wait_time_poller/`.
Verified recoverable gaps become crisp, plain-language User-Value `tk` tickets routed to owning pods with `file:line` evidence and falsifiable acceptance criteria.
Verified false leads and honest ceilings ("the rind") are recorded in `## Prior Decisions & Tradeoffs` so future waves never re-audit settled ground.

## Architecture & Key Anchors

- **Tier-C Silver-to-Gold mirror rollups seam (`0 / 4` wired into `sources/`, `answers/`, `site/`):**
  - `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:build_rollups_from_local_files` & `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:TABLE_SPECS` (2,886L; merged `5050d1a` + `abb4c26`) emit 4 compact (`<= 5 MB`), 10-gate-verified, `k >= 11` suppressed Parquets (`silver_cvr_county_forensics_rollup` 32 cols, `silver_cvr_ballot_method_rollup` 12 cols, `silver_enr_ballot_mode_rollup` 17 cols, `silver_coverage_rollup` 17 cols; `0 / 78` `read.py:PRIVATE` hits) matching `read.py:MIRROR_KEY_RE` byte-for-byte.
  - `read.py:read_parquet` and `read.py:_download_r2_mirror_to_file` already support SHA-256-pinned R2 mirror Parquets, yet `0 / 4` appear in `sources/`, `project.ddk.json`, `answers/sources.json`, `answers/tables/`, `catalog.json`, `wording.json`, `columns.json`, or `site/` (while `answers/tables/ballot_records.sql` covers only 6 legacy CVR tables and `site/src/server/districts.ts:loadDistricts` projects `0 / 12` `cvr_*` columns from `mart-8-cd-rollups-cvr-forensics`).
- **2026 voting-place registry & Milwaukee mirror seam (`0 / 4` counts surfaced; orphan year-blind caveat):**
  - `sources/voting_places_2026.json` (26 official feeds across MD, SC, TN, VA, DC, and 15 major counties including Milwaukee's `97f9619` `merged_copy` + `mirror_key`) + `nc_polling_places` + `md_dropbox_pdf` feed 6 `registry_*` columns across 414 counties (18 states + D.C., strictly `Year >= 2024`) via `answers/tables/registry_sites.sql` into `answers/tables/mart_4_polling_access_voter_exp.sql` (`answers/contracts/mart_4_polling_access_voter_exp.json`).
  - `site/src/server/data-service.ts:buildCoreStoreFromTables` projects only `2 / 6` columns (`registry_is_partial_county_feed`, `registry_covered_jurisdiction_name`), dropping `registry_polling_site_count`, `registry_dropbox_count`, `registry_early_vote_site_count`, and `registry_ada_accessible_share` (133 VA localities).
  - `site/src/server/analytics.ts:KNOWN_PARTIAL_COUNTY_REGISTRY_FEEDS` still includes phantom `'25025': 'Boston'` (absent from `sources/voting_places_2026.json` and `answers/tables/registry_sites.sql`), and `site/src/server/data-service.ts:getCountyDetail` + `site/src/server/core-store.ts:buildSyntheticCountyRecord` stamp partial-feed warnings across all historical years (`2004-2024`) even while rendering zero registry counts.
- **North Dakota & EAVS `-88`/`-99` `showCount` parity seam (`65d170d` + `568cb67`):**
  - `answers/tables/jurisdictions.sql` (`65d170d`) leaves North Dakota `regist_tot`/`regist_actv` NULL and `site/src/server/data-service.ts:readOffices` + `site/src/server/offices.ts:readCounts` mark `notApplicable` / `notAvailable` per office, so rate rows render `"Does not apply"` (`site/src/server/missing.ts:MISSING_LABEL`).
  - `site/src/server/missing.ts:showCount` accepts no sentinel reason and unconditionally falls back to `"No number"`, so `site/src/server/data-service.ts:getStateDetail` (`site/src/client/pages/StatePage.tsx:StatePage`), `site/src/server/data-service.ts:getCountyDetail` (`site/src/client/pages/CountyPage.tsx:CountyPage`), and `site/src/server/data-service.ts:getTownDetail` (`site/src/client/pages/TownPage.tsx:TownPage`) render `"No number"` for North Dakota's headline `"Registered voters"` KPI (`1` state + `53` counties) and any EAVS `-88`/`-99` total count.
- **Non-survey table corrections seam (`0 / 1,231` surfaced):**
  - `site/src/data/table_corrections.csv` (1,139 rows across 6 tables) loaded by `site/src/server/table-corrections.ts:TABLE_CORRECTIONS` (`site/src/server/ddk-client.ts:loadParquetTable`) + `answers/assets/table_corrections.csv` (92 rows across 4 tables, omitted from `site/package.json` and `site/src/static/sources.ts`) remain unwired in `site/src/server/data-library.ts:buildTableDetail`, `site/src/client/pages/DataTablePage.tsx:DataTablePage`, and `site/src/client/pages/MethodPage.tsx:MethodPage`.
- **Published DDK catalog join relationships & live wait-time seams:**
  - `publish.py:add_links` and `publish.py:add_tables` emit top-level `relationships` ignored by `site/src/server/catalog.ts:catalogRecords` (`madeFrom` only).
  - `site/src/data/feeds.json` (34 feeds; duplicate FIPS `34005`) feeds empty `mockStore` on `site/src/server/data-service.ts:getWaitTimesPayload` (`site/src/client/pages/WaitTimesPage.tsx:WaitTimesPage`), while `tools/wait_time_poller/src/index.ts:handleFetchRequest` exposes only `/health` and secret-gated `POST /canary`.

## Invariants & Gotchas

- **Measure live files before filing:** Always verify `read.py:PRIVATE` against candidate column names, check `answers.py:contract_columns` for `shared/` resolution, and inspect `git log` history (e.g., progressive `answers/assets/check_tests.csv` runs) before calling a gap recoverable.
- **Rule 2 honesty on snapshots, partial feeds & overlays:** Always surface Milwaukee's Dec 24, 2026 saved-snapshot note (`sources/voting_places_2026.json`) and Cambridge/Detroit/Milwaukee city-only caveats directly alongside rendered 2026 registry counts (never as year-blind orphan warnings); warn downloaders when `site/src/server/table-corrections.ts:correctTable` patches raw Parquet files.
- **Preserve Silver-to-Gold fail-closed invariants downstream:** Any `sources/` or `answers/` wiring of `build_silver_gold_rollups.py` outputs must preserve `trust_lane` separation, quarantined/partial rate masking (`reconciliation_grade`), and nullable `k >= 11` suppressed cells without coercing nulls to `0`.
- **Keep wait-time portal links distinct from raw API URLs:** Add explicit human-viewable `portal_url` fields while keeping `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` fail-closed.
- **Deduplicate & check ticket hygiene before handoff:** Always run `tk ls`, `tk_cluster.py search --status all`, and `tk_cluster.py hygiene` (using full repo-relative file paths in tickets) against the shared primary `.tickets/` ledger; never stage `.tickets/` or literal home paths in git.
- **Strict read-only specialist boundary:** `expert-juice` never edits production code, never runs `publish.py --publish`, and never deploys `tools/wait_time_poller/wrangler.jsonc`.

## DI Seams & Test Surface

- **Schema & metadata audit (zero network writes):** `python3 -S -B` AST/JSON checks over `sources/*.json`, `answers/contracts/*.json`, `read.py:PRIVATE`, and `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:TABLE_SPECS`.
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
| Column descriptions & internal contracts | Mark **RIND** — `0 / 1,167` missing descriptions after `shared/` resolution; `checked_answers`/`numbers_by_state`/`values_by_place` are unpublished internal validators | Filing false gaps from raw contract JSON or adding wording for internal tables | `answers.py:contract_columns` · `answers/contracts/checked_answers.json` |
| `568cb67` `MIN_COVERAGE=0.5` & `votes` KPI | Mark **RIND** — all site surfaces read exported `MIN_COVERAGE` (`50%`) and `MIN_FULL_COVERAGE` (`95%`) dynamically, and `votes` now uses `countStates(reporting)` (`"50 states and D.C."`) | Filing a stale-threshold ticket where zero hardcoded `80%` rate-coverage strings remain | `site/src/server/offices.ts:MIN_COVERAGE` · `site/src/server/topic-pages.ts:buildTopicDetail` |
| `568cb67` `check_tests.csv` 9 progressive runs | Mark **RIND / Defer** — rows 1–9 (`32` -> `39` of `50`, Dec 25–26) reflect iterative check upgrades; `MethodPage` & `question-pages.ts` intentionally display the newest run (`39/50`) | Treating earlier dev runs as a hidden accuracy drop rather than progressive history | `answers/assets/check_tests.csv` · `site/src/client/pages/MethodPage.tsx:MethodPage` |
| `77f30bb` `survey_totals.sql` county rule | Mark **RIND** — internal quality-rule SQL fix for traded-in-county rows with zero unwired visitor surface | Filing a UI ticket for an internal SQL check | `sources/survey_totals.sql` |
| District Manski bounds & partial-county flags | Mark **RIND** — `mart_8` split-county Manski bounds and `mart_2`/`mart_3` `is_partial_county_reporting` flags are already loaded and surfaced | Duplicating already-shipped UI caveat wiring | `site/src/server/districts.ts:buildDistrictDetail` · `site/src/server/data-service.ts:buildCoreStoreFromTables` |
| `survey.yml` transitive quality & existing tickets | Avoid duplicates — DDK `plan_tables` runs transitive deps; Silver modularization (`seaadd-zhtf`) and site search (`sej3dd-ewv4`, `sesfdd-mp48`) are already tracked | Re-filing overlapping tickets in shared `.tickets/` ledger | `sources/survey_changed_values.json` · `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py` |

## Refactor Backlog

- **P1 (`sejw8dd-xjvw`, `expert-ingestion`, Tier 1, linked `seaadd-zhtf`, blocks `sejw8dd-uf9j`):** Register the 4 SHA-256-pinned Tier-C Silver-to-Gold R2 mirror Parquets from `build_silver_gold_rollups.py` as ODCS source contracts in `sources/` and `project.ddk.json`.
- **P1 (`sejw8dd-uf9j`, `expert-answers`, Tier 1, depends on `sejw8dd-xjvw`, linked `seaadd-zhtf`):** Wire the 4 Tier-C Silver-to-Gold rollup sources into `answers/sources.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `wording.json`, and `columns.json` preserving `trust_lane`, quarantine, and `k >= 11` invariants.
- **P1 (`sejw8dd-dkvr`, `expert-site`, Tier 1):** Surface 2026 `registry_polling_site_count`, `registry_dropbox_count`, `registry_early_vote_site_count`, and VA `registry_ada_accessible_share` (`414` counties, incl. Milwaukee `97f9619` mirror) on `CountyPage` & topic pages, drop phantom Boston (`25025`), and gate partial-county warnings strictly to `Year >= 2024` rendered counts.
- **P1 (`sejw8dd-0hu0`, `expert-site`, Tier 1):** Thread `not_applicable` / `not_available` sentinel state through `site/src/server/missing.ts:showCount` and `shownTotals`/`shownInCounty`/`shownInTown` so North Dakota (`1` state + `53` counties) and EAVS `-88`/`-99` KPI totals render `"Does not apply"` / `"Not available"` instead of `"No number"`.
- **P1 (`sej3dd-itpt`, `expert-site`, Tier 1):** Surface all 1,231 primary-source `table_corrections.csv` entries (1,139 site overlay + 92 `answers/assets/table_corrections.csv`) on `/data/:alias` and `/how-we-know`, and warn downloaders when site overlays patch raw Parquet files.
- **P1 (`sej3dd-ewv4`, `expert-site`, `in_progress`, linked `sesfdd-mp48`):** Index all 435+ congressional districts and all 9 `TOPICS` in `site/src/server/data-service.ts:getSearchIndex` and `site/src/server/search.ts:searchIndex`.
- **P2 (`sej3dd-v2h8`, `expert-site`, Tier 1):** Parse `catalog.ddk.json` `relationships` in `site/src/server/catalog.ts` and render a "Tables that join to this one" panel on `site/src/client/pages/DataTablePage.tsx`.
- **P2 (`sej3dd-86te`, `expert-site`, Tier 1, linked `sej3dd-b6g4`):** Surface `poll_schedule`, `wait_measurement_type`, clear Burlington County NJ names (`34005`), and validated county `portal_url` links on `site/src/client/pages/WaitTimesPage.tsx`.
- **P2 (`sej3dd-b6g4`, `expert-silver-tools`, Tier 1, linked `sej3dd-86te`, `sestddd-blpa`, `seeufdd-55az`):** Expose a public, read-only, `ALLOWED_TELEMETRY_KEYS`-projected latest-snapshot read path from `tools/wait_time_poller/src/index.ts`.
