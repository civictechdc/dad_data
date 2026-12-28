# Cross-Pod Architectural Tradeoffs (`docs/context/`)

Durable tradeoffs and rejected alternatives that span multiple pods in `dad_data`. Update when a cross-pod decision changes; prune obsolete entries instead of appending logs.

- **Last verified commit:** `cd6d7fe` (`eavs_clc` `7150dac`)

## 1. Keep `eavs_clc` Equal to Upstream; Migrate Custom Logic Into `dad_data`

- **Decision:** Keep `$HOME/Work/eavs_clc` scoped strictly to upstream `civictechdc/eavs_clc` plus open upstream PRs (`#39, #40, #41, #42, #44, #45`, commit `71a677a`, merge `3a441c4`; `767e2d6`'s USDA fixes were reverted by `3a441c4`), and move `dad_data`-specific logic natively into `dad_data` (`functions/`, `sources/`, `answers/`, `tools/`).
- **Why:** Long-lived private forks create silent drift (e.g., `eavs.io` was already deleted in `3a441c4` while `dad_data` still pins `mikewolfd/eavs_clc@b670ddbd07`). Every change kept in `eavs_clc` must be justifiable as an upstream PR.
- **Cost:** Temporary pin in `pyproject.toml` until the 4 `functions/` imports, `answers.py:asset_file` fallback, and carried-over survey tables migrate; tracked by `expert-eavs-upstream`.

## 2. Single Source of Truth for Live Wait-Time Feed Normalization

- **Decision:** Store `site/src/normalize.ts` and `site/src/data/feeds.json` in `site/` (owned by `expert-site`) and import them from `tools/wait_time_poller`.
- **Why:** Prevents PII-allowlist drift between the edge Worker that ingests live county feeds and the website that reads/displays them.
- **Enforcement:** `.github/workflows/tools.yml` triggers on changes to `site/src/normalize.ts` and `site/src/data/feeds.json`.

## 3. Separate Curated Assets vs. Site-Specific Table Corrections

- **Decision:** `answers/assets/{corrections,upstream_errata,check_tests,state_files}.csv` feed both DocSpec rules and `site/dist/data/` (copied at build time via `site/package.json`), whereas `site/src/data/table_corrections.csv` (1,140L) is maintained separately from `answers/assets/table_corrections.csv` (93L).
- **Tradeoff:** Fast site-level wording/table annotation without rebuilding DocSpec, at the cost of checking both files when auditing correction parity.

## 4. Keep `ddk-catalogs/eavs-clc/` Live Catalog Keys Stable During Decoupling

- **Decision:** Retain live R2 paths (`ddk-catalogs/eavs-clc/releases` and `ddk-catalogs/eavs-clc/current.json` in `catalog.json`) and `DEFAULT_CATALOG_DATASET = "eavs-clc"` in `r2_silver_intake` even while removing Python/URN fork dependencies elsewhere.
- **Why:** Downstream consumers (`dad.spicygov.ai` and `vote.civictechdc.org`) read those exact live keys. Renaming them without a coordinated dual-publish window breaks readers.

## 5. Independent Tool Lockfiles Over One Monolithic Root Environment

- **Decision:** Each subproject under `tools/` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`) and `site/` keeps its own `pyproject.toml`/`uv.lock` or `package.json`/lockfile.
- **Why:** Heavy OS/optional deps (`poppler`, `tesseract`, `qpdf`, `duckdb` CLI v2.0.1, `splink`, `@cloudflare/vitest-plugin`, Playwright) stay isolated from the lean root `dad_data` CI check (`check.yml`).
- **Cost:** Must run `uv run --locked` / `npm test` inside each subproject directory; root `uv run pytest` does not cover `tools/**` or `site/**`.

## 6. Fail-Closed Release Gates & Immutable Content-Addressed Catalogs

- **Decision:** `publish.py` refuses both rehearsal and `--publish` unless (a) `out/answers/finished.json` matches current code + output checksums, (b) `wrong_rows` is empty, (c) replaced survey tables pass `survey.yml` rules, and (d) any value diff vs. live carries checksum-scoped reasons in `expected_changes.json`.
- **Why:** Silent upstream truncation or accidental regression must never overwrite a published civic dataset. Immutable content-addressed file paths preserve earlier releases; `whole_answer` bypasses DDK's silent 8 MiB response truncation.

## 7. Conservative Thread Limits in DocSpec Jobs

- **Decision:** `limits.json` sets `compute_threads: 4` (source ingestion), while `answers/limits.json` sets `compute_threads: 1` (answer SQL assembly); both cap memory and scratch at 8 GiB (`8589934592` bytes) and `batch_rows: 8192`.
- **Why:** Deterministic, low-memory answer builds and CI stability on `ubuntu-latest` (`check.yml` / `survey.yml` 45-minute timeout).

## 8. Positive Allowlists & Privacy Stopping Over Blocklists Alone

- **Decision:** Three independent privacy fences fail closed before data enters tables or R2:
  - `read.py:PRIVATE` stops ingestion on voter-identifying column names (allowing aggregate counts like `births2020`).
  - `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py` classifies restricted licenses/private enclaves + hard PII columns; `nc_mail_arrival` applies k=11 primary + complementary suppression; `voter_panel_partner_kit` runs `assert_voter_aggregate_pii_clean`.
  - `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS` projects live wait-time feeds onto an explicit allowlist, stripping staff/editor/POC fields at the Cloudflare edge.
- **Why:** Public civic datasets must never leak individual voter, staff, or restricted-license data.

## 9. Separate Live Express Server + Plain-File Static Site Build

- **Decision:** `site/` supports both an Express 5 server (`dist/server.js`) and a static plain-file export (`site/src/static/build.ts` -> `dist/site/`), with both tested in `.github/workflows/site.yml` via Playwright E2E.
- **Why:** Static hosting keeps `vote.civictechdc.org` fast, cheap, and resilient during Election Night traffic spikes while keeping full server-side parity for local dev and API contract tests.

## 10. Split Large Monolith Files Along Domain Seams (Opportunistic Ratchet)

- **Decision:** Several mature engines (`read.py` 1,528L, `site/src/server/data-service.ts` 3,422L, `r2_silver_intake` modules 3k–6.5kL) are larger than ideal. Do **not** rewrite them wholesale; instead apply a no-growth ratchet and extract cohesive seams only when fixing bugs or adding features inside the file (e.g., Wave 1 shrank `site/src/server/analytics.ts` from 1,001L to 948L via `site/src/server/errata-match.ts` [101L] and split `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge.py` from 2,058L to a 48L facade across 4 sibling modules).
- **Why:** Avoids churning tested election pipelines and keeps every PR small, reversible, and independently verifiable.
