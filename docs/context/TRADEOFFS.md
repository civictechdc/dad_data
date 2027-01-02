# Cross-Pod Architectural Tradeoffs (`docs/context/`)

Durable tradeoffs and rejected alternatives that span multiple pods in `dad_data`. Update when a cross-pod decision changes; prune obsolete entries instead of appending logs.

- **Last verified commit:** `7794205` (2026-12-28; `eavs_clc` `c80a615`)

## 1. Keep `dad_data` Unpinned; Use `mikewolfd/eavs_clc` `main` as Active Upstream Integration Branch

- **Decision:** Keep `dad_data` completely unpinned from `eavs` (`7794205`, closing `seeufdd-159w` & `seeufdd-k5bb`) with all custom logic living natively in `dad_data` (`functions/`, `sources/`, `answers/`, `tools/`), and treat `mikewolfd/eavs_clc` `main` (`c80a615`) as the active integration branch where clean, minimal upstream-targeted PRs (`#39–#45` plus `767e2d6`'s USDA/download fixes) merge to keep `eavs_clc` current while upstream `civictechdc/eavs_clc` PRs await review.
- **Why:** Eliminates hidden fork-pin coupling in `dad_data` while preventing `eavs_clc` itself from going stale during upstream review; every commit merged into `mikewolfd/eavs_clc` `main` still stays strictly upstream-scoped (zero `dad_data`-only drift).
- **Status:** All 4 `functions/` migrations (`eric_membership`, `precinct_towns`, `notice_reason_shares`, `state_survey_ratios`), `moved_rows.csv`, and `answers/assets/` geo CSVs landed natively in `dad_data` (`7794205`), and `mikewolfd/eavs_clc` `main` (`c80a615`) passes `30/30` `pytest` + `ruff` cleanly. Non-blocking legacy touchpoints (`seeufdd-dz38`, `seeufdd-55az`, `seeufdd-9jwt`, `seeufdd-ifdw`) stay tracked by `expert-eavs-upstream`.

## 2. Single Source of Truth for Live Wait-Time Feed Normalization

- **Decision:** Store `site/src/normalize.ts` and `site/src/data/feeds.json` in `site/` (owned by `expert-site`) and import them from `tools/wait_time_poller`.
- **Why:** Prevents PII-allowlist drift between the edge Worker that ingests live county feeds and the website that reads/displays them.
- **Enforcement:** `.github/workflows/tools.yml` triggers on changes to `site/src/normalize.ts` and `site/src/data/feeds.json` and routes both to `wait_time_poller` in its fail-closed `changes` gate.

## 3. Separate Curated Assets vs. Site-Specific Table Corrections

- **Decision:** `answers/assets/{corrections,upstream_errata,check_tests,state_files}.csv` feed both DocSpec rules and `site/dist/data/` (copied at build time via `site/package.json`), whereas `site/src/data/table_corrections.csv` (1,140L) is maintained separately from `answers/assets/table_corrections.csv` (93L).
- **Tradeoff:** Fast site-level wording/table annotation without rebuilding DocSpec, at the cost of checking both files when auditing correction parity.

## 4. Keep `ddk-catalogs/eavs-clc/` Live Catalog Keys Stable During Decoupling

- **Decision:** Retain live R2 paths (`ddk-catalogs/eavs-clc/releases` and `ddk-catalogs/eavs-clc/current.json` in `catalog.json`) and `DEFAULT_CATALOG_DATASET = "eavs-clc"` in `r2_silver_intake` even while removing Python/URN fork dependencies elsewhere.
- **Why:** Downstream consumers (`dad.spicygov.ai` and `vote.civictechdc.org`) read those exact live keys. Renaming them without a coordinated dual-publish window breaks readers.

## 5. Independent Tool Lockfiles Over One Monolithic Root Environment

- **Decision:** Each subproject under `tools/` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`) and `site/` keeps its own `pyproject.toml`/`uv.lock` or `package.json`/lockfile.
- **Why:** Heavy OS/optional deps (`poppler`, `tesseract`, `qpdf`, `duckdb` CLI v2.0.1, `splink`, `@cloudflare/vitest-plugin`, Playwright) stay isolated from the lean root `dad_data` CI check (`check.yml`), with PR execution gated per-tool via §13.
- **Cost:** Must run `uv run --locked` / `npm test` inside each subproject directory; root `uv run pytest` does not cover `tools/**` or `site/**`.

## 6. Fail-Closed Release Gates & Immutable Content-Addressed Catalogs

- **Decision:** `publish.py` refuses both rehearsal and `--publish` unless (a) `out/answers/finished.json` matches current code + output checksums, (b) `wrong_rows` is empty, (c) replaced survey tables pass `survey.yml` rules, and (d) any value diff vs. live carries checksum-scoped reasons in `expected_changes.json`. `--publish` also needs the site's live tests to have passed on exactly that release (`out/rehearsal/tested.json`, same release number).
- **Why:** Silent upstream truncation or accidental regression must never overwrite a published civic dataset. Immutable content-addressed file paths preserve earlier releases; `whole_answer` bypasses DDK's silent 8 MiB response truncation.

## 7. Conservative Thread Limits in DocSpec Jobs

- **Decision:** `limits.json` sets `compute_threads: 4` (source ingestion), while `answers/limits.json` sets `compute_threads: 1` (answer SQL assembly); both cap memory and scratch at 8 GiB (`8589934592` bytes) and `batch_rows: 8192`.
- **Why:** Deterministic, low-memory answer builds and CI stability on `ubuntu-latest` (`check.yml` / `survey.yml` 45-minute timeout).

## 8. Positive Allowlists & Coupled Disclosure Controls Over Blocklists or Independent Cell Masking

- **Decision:** Three independent privacy fences fail closed before data enters tables or R2:
  - `read.py:PRIVATE` stops ingestion on voter-identifying column names (allowing aggregate counts like `births2020`).
  - `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py` classifies restricted licenses/private enclaves + hard PII columns; `tools/nc_mail_arrival/suppression.py:validate_k_threshold` fails closed on `< 11`/non-`int`/`bool` `threshold` or `min_threshold`, `tools/nc_mail_arrival/suppression.py:apply_k11_primary_and_complementary_suppression` enforces 2D residual-slack `>= k` closure across `ballots_sent`/`ballots_returned`, derived `arrived_post_eday`/`share_arrived_by_t0`, and coupled `ballots_cured <= ballots_accepted` (rolling over to `ALL_SUPPRESSED` when slack fails), and `tools/nc_mail_arrival/zip_filters.py:select_nc_zip_csv_members` strips `__MACOSX/` and `._*` AppleDouble ZIP entries; `voter_panel_partner_kit` runs `assert_voter_aggregate_pii_clean`.
  - `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` projects live wait-time feeds onto an explicit allowlist, stripping staff/editor/POC fields at the Cloudflare edge.
- **Why:** Independent cell-only masking or blocklists leak hidden counts below `k = 11` via county-total subtraction, rate algebra (`share_arrived_by_t0 * ballots_returned`), and subset bounds (`ballots_cured <= ballots_accepted`).

## 9. Separate Live Express Server + Plain-File Static Site Build

- **Decision:** `site/` supports both an Express 5 server (`dist/server.js`) and a static plain-file export (`site/src/static/build.ts` -> `dist/site/`), with shared pure browser-safe search (`site/src/server/search.ts:searchIndex` fed by `site/src/server/search-index.ts:buildSearchIndex`) tested across both modes in `.github/workflows/site.yml` via Playwright E2E.
- **Why:** Static hosting keeps `vote.civictechdc.org` fast, cheap, and resilient during Election Night traffic spikes while keeping full server-side parity for local dev and API contract tests.

## 10. Split Large Monolith Files Along Domain Seams (Opportunistic Ratchet)

- **Decision:** Mature engines (`read.py` 1,528L, `site/src/server/data-service.ts` 3,381L, `r2_silver_intake` modules 3k–6.5kL) are larger than ideal. Do **not** rewrite them wholesale; instead apply a strict no-growth ratchet and extract cohesive seams on touch—and keep new/modified test suites `< 1,000`L (`tests/test_survey_oom_parity.py` compacted to `964`L; new `tests/test_known_errors.py` `894`L instead of growing 2,050L `tests/test_answer_tables.py`).
- **Evidence:** Wave 1 shrank `site/src/server/analytics.ts` (`1,001L -> 948L`) via `errata-match.ts` (`101L`) and split `gold_bridge.py` (`2,058L -> 48L` facade + 4 modules); Wave 2 shrank `site/src/server/data-service.ts` (`3,422L -> 3,381L`) via `search-index.ts` (`81L`) and `tools/nc_mail_arrival/reingest_nc_mail_dates.py` (`1,763L -> 1,388L`) via `suppression.py` (`678L`) and `zip_filters.py` (`35L`).
- **Why:** Avoids churning tested election pipelines and keeps every PR small, reversible, and independently verifiable.

## 11. Single-Pass Narrow Rollups & Window Medians Over Wide CTEs in DataFusion

- **Decision:** In heavy `sources/survey_*.sql` rules (`sources/survey_traded_rows.sql`, `sources/survey_usual_numbers.sql`, `sources/survey_odd_states.sql`), replace wide multi-referenced CTEs, `median()`, and correlated `JOIN`s inside `EXISTS` with narrow single-pass office rollups (`<= 11` accumulators), leave-one-out window-rank medians on compact aggregates, and small-table `RIGHT JOIN` build sides.
- **Why:** DataFusion's 4.0 GB `FairSpillPool` inlines multi-reference wide CTEs and OOMs on multi-operator `median()` / large-left `LEFT JOIN` plans (e.g., `sources/survey_odd_states.sql` OOM'd live CI run `52294821662`, then dropped to 1,903 MiB peak with `156/156` parity and 74/74 `survey.yml` completion in `17f101c`). Because DuckDB unit tests alone mask DataFusion planner differences, `.github/workflows/check.yml` (`build` job) runs real `docspec`-backed DataFusion parity tests.

## 12. Explicit Errata Geography Scoping Over Blanket Empty-Places Escalation

- **Decision:** In `answers/tables/known_errors.sql`, emit `is_statewide=true` only for explicit `scope='statewide'`, tracked legacy statewide exceptions, and empty-`places` `statewide`/`territory_statewide` overrides; emit local rows from both explicit 10-digit `places` AND uncovered `local_corrections` (e.g., `IL_BOARD_PEORIA`, `IL_BOARD_AURORA`, WI MCDs), mapping municipal boards and merged cities via `ct_towns`, `historical_places`, `eavs_geo_bridge`, and `split_cities` with `is_whole_county=false`.
- **Why:** Treating `e.places IS NULL` as statewide falsely escalated 10 WI/ME cycles to every county in the state, whereas gating `local_corrections` strictly on `e.places IS NULL` silently dropped mixed-place municipal boards absent from 10-digit `places`.

## 13. Zero-Third-Party Fail-Closed CI Change Routing & Self-Healing Caches

- **Decision:** Gate per-tool jobs in `.github/workflows/tools.yml` with inline stdlib `python3` + `git diff --name-only --no-renames -z HEAD^1 HEAD` (failing closed to all 5 jobs on `push`, non-merge checkouts, workflow edits, empty diffs, or unmapped `tools/` paths), use PR-only `concurrency` (`github.run_id` outside PRs), and verify/self-heal cached runtimes (`playwright install --with-deps chromium`; `rm -rf` + `FORCE INSTALL spatial;` + `LOAD spatial;` for DuckDB).
- **Why:** Avoids supply-chain risk from third-party path-filter Actions, prevents pending-queue cancellation on rapid `main` pushes, and stops partial or corrupted caches from breaking CI while cutting redundant single-tool PR runtime.

## 14. Disclosed `<1%` EAVS Mail-Rate Tolerance vs. Strict Conservation on Counts & Funnels (Decision A3)

- **Decision:** Keep derived EAVS Section C *rates* (`mart_2_mail_rejection_lost_votes`, `mart_4_polling_access_voter_exp`, `mart_9_vcu_jurisdictions`, `district_rates`, `state_survey_ratios`) when `mail_count + mail_rej_tot` exceeds `mail_ret` by `< 1%` (`< 1.01 * mail_ret`, while still requiring `mail_count <= mail_ret` and `mail_rej_tot <= mail_ret`), paired with mandatory ballot-gap disclosure, `<= 100%`-capped return-rate bounds, multi-office `K of N` scope wording, and `publishableAsFact: false` in the County Press Kit (`site/src/server/mail-gap.ts`, `county-press-kit.ts`, `explore.ts`, `mail-essay-act1.ts`). Retain strict zero-tolerance conservation (`counted + rejected <= returned`) on derived ballot *counts* (`eavs_unreturned_mail_count`, `estimated_unreturned_plus_rejected_mail` in `mart_2_mail_rejection_lost_votes.sql`) and ballot-level state funnels (`mail_lifecycle_funnel_7state.sql`, `state_admin_mail_*`).
- **Why:** Minor EAVS accounting overlaps (e.g., 1 ballot in 1.35M in Los Angeles 2018 or VT 2024 rejected ballots omitted from `C1b`) move rates by `< 1` percentage point, so blanket withholding hid entire states while disclosed retention honors Rule 1 and Rule 3; subtractive counts and ballot-level state files remain strict because any overlap invalidates exact totals.
