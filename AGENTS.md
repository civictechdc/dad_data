# AGENTS.md — `dad_data` Engineering & Agent Guide

Operating rules, privacy/integrity boundaries, verification commands, pod ownership, and pinned standards for human contributors and AI coding agents in `dad_data` (remote `civictechdc/dad_data`, site `vote.civictechdc.org`).

## Mission & 3-Rule Data Integrity Mandate

Every table, tool, script, and site page obeys [`README.md`](README.md#show-the-data-and-show-where-it-is-inconsistent):

1. **Show what was filed.** Keep conflicts visible next to evidence; empty means the source has no value, never a silent removal.
2. **Normalize freely; never change a value without explaining it.** Record as-filed value, new value, reason, and evidence (`answers/assets/corrections.csv`, `upstream_errata.csv`, `table_corrections.csv`, `doubtful_numbers.csv`).
3. **Don't build on an inconsistent number.** Exclude inconsistent values from rates, totals, rankings, and findings; label unverified anomalies `"Unusual, not proven wrong"`.

## Pinned Standards (Read Before Editing)

- **[`docs/CODE_STYLE.md`](docs/CODE_STYLE.md):** XP simple design, 80/20 DI, fail-closed privacy/data gates, DRY, DX, LLMX, file-size budgets & god-file no-growth ratchets, Python + ODCS/SQL + TypeScript/React/Workers rules, and `eavs_clc` migration policy.
- **[`docs/TEST_PLANNING.md`](docs/TEST_PLANNING.md):** 5-point XP test plans, 5-tier verification pyramid, planted negative controls, zero dark tests, exact CI parity commands, and honest reporting.
- **[`docs/DOC_STANDARD.md`](docs/DOC_STANDARD.md):** 5 documentation tiers, exact 6-heading structure and line caps for `docs/context/<area>.md`, visitor-copy single source of truth, and zero-leak hygiene.
- **[`docs/DATA_GUIDELINES.md`](docs/DATA_GUIDELINES.md):** `L0 → L3` data engineering spine, sentinel/denominator/coverage/bitemporal geography quality rules, 3-leg trust & `k >= 11` integrity/privacy isolation, and defensible search/insights standards.
- **[`docs/context/INDEX.md`](docs/context/INDEX.md):** Read `INDEX.md`, `TRADEOFFS.md`, and the matching `docs/context/<area>.md` brief before editing an area so every session starts with verified anchors and rejected tradeoffs.

## Repository Layout

| Area | Role | Key Anchors / Stack |
| --- | --- | --- |
| `sources/`, `shared/`, `functions/`, `read.py` | Public source contracts, shared columns, reusable SQL helpers, polite downloader/reader | ODCS, DocSpec, `httpx`, `Protego`, `pdfplumber`, `pyarrow`, `calamine` |
| `answers/`, `answers.py`, `answers.ddk.json` | 35 multi-source answer tables + deterministic single-threaded SQL build | `answers/limits.json` (`compute_threads: 1`), `recipe()`, `table_corrections.csv` |
| `publish.py`, `catalog.json`, `wording.json`, `columns.json`, `plain_words.json`, `publishers.json`, `expected_changes.json` | Release rehearsal, live catalog publish, visitor copy, SHA-256 change caps, rollback | `whole_answer`, `unchecked_survey`, ETag-guarded pointer swap, `--restore` |
| `site/` | First-class web app (`vote.civictechdc.org`): Express 5 server + static site build | React 19, TS 5.8, Vite 8, Tailwind v4, Bun, `hyparquet`, Playwright E2E |
| `tools/r2_silver_intake/` | Private R2 raw-to-Silver intake, ODCS v3.2.0 gate, audit, enclave & release publish | `pii_policy.py`, `silver_odcs_gate.py`, `publish_silver_release.py`, DuckDB |
| `tools/nc_mail_arrival/`, `tools/voter_panel_partner_kit/` | Privacy-preserving voter-derived counts with `k >= 11` suppression | 2D primary + complementary suppression, `ALL_SUPPRESSED` rollovers |
| `tools/wait_time_poller/` | Standalone Cloudflare Worker polling county ArcGIS wait-time feeds | `src/index.ts`, imports `site/src/normalize.ts` & `site/src/data/feeds.json` |
| `tools/survey_error_evidence/` | Workbook tracing survey errors across joining scripts, annual files, and offices | `evidence.py`, consumes `moved_rows.csv` from `eavs_clc` |
| `scripts/run_check_tests.py` | Plants synthetic mistakes into survey copies to verify survey checks catch them | Populates `answers/assets/check_tests.csv` (merged checks on `main` only) |

## Non-Negotiable Safety, Privacy & Operational Invariants

1. **Zero leaks:** never commit absolute home directory paths or tilde shortcuts (use `$HOME/...` in docs and `Path.home()` in Python), private hostnames, secrets, tokens, or raw voter records.
2. **Fail-closed PII & compliance gates:**
   - `read.py`: `PRIVATE` regex refuses voter-level PII unless reviewed in `not_personal` or constrained in `only_values`; Socrata requires server-side `group`; `XML_FORBIDDEN` blocks DTD/XXE; `Protego` enforces `robots.txt` + `by_hand: true` stop rule. Never bypass WAFs, CAPTCHAs, or `robots.txt`.
   - `tools/r2_silver_intake/`: enforce `pii_policy.py` (`PRIVATE_RESTRICTED_LICENSE`) and `assert_no_private_leaks` (`r2_silver_intake/cli/__init__.py`) before R2 uploads and receipt writes.
   - `tools/nc_mail_arrival/` & `tools/voter_panel_partner_kit/`: enforce `k >= 11` 2D primary + complementary disclosure control (`DEFAULT_MIN_CELL_K = 11`, `ALL_SUPPRESSED` rollover).
   - `tools/wait_time_poller/` & `site/src/normalize.ts`: strict edge-side positive allowlist dropping editor/POC PII; `MANUAL_CANARY_TOKEN` fails closed (`503` unconfigured, `401` unauthorized).
3. **Graceful degradation on upstream `403`:** preserve prior verified partition rows with explicit warning annotations and retained refusal evidence so healthy siblings still update. Never enable paid proxy/scraping routes without explicit authorization.
4. **Deterministic builds & release safety:** keep `answers/limits.json` at `compute_threads: 1`. `answers.py` refuses unused `table_corrections.csv` and broken rows. `publish.py` requires `finished.json`, `unchecked_survey` clearance, SHA-256-bound `expected_changes.json` entries for diffs, and ETag-guarded swap + readback verify. `publish_silver_release.py` shards (`DEFAULT_SHARD_MAX_BYTES = 180 MiB`, under 280 MiB cap) and fails closed on missing carried-forward objects.
5. **Cross-boundary seams (always check both sides):**
   - `site/src/normalize.ts` & `site/src/data/feeds.json` → imported by `tools/wait_time_poller/src/index.ts`.
   - `answers/assets/{corrections,upstream_errata,check_tests,state_files}.csv` → copied by `site/package.json` into `site/dist/data/`.
   - Site visitor copy comes from catalog JSON (`wording.json`, `columns.json`, `plain_words.json`, `publishers.json`), never silently stripped.
6. **God-file no-growth ratchet:** never grow `> 1,000`-line files (20 files `> 1,100`L, 21 files `>= 1,100`L in `tools/r2_silver_intake/r2_silver_intake/`, 6 files in `site/src/`, `export_partner_churn.py`, `reingest_nc_mail_dates.py`, `helpers.py`, `read.py`, `wait_time_poller/src/index.ts`). Carve the touched seam into a cohesive sibling module first; full LOC list lives in [`docs/CODE_STYLE.md#7-refactoring-file-sizing--module-structure`](docs/CODE_STYLE.md#7-refactoring-file-sizing--module-structure).
7. **Re-read live state before guarded writes:** query live catalog/pointer state immediately before `--publish` or guarded refreshes.
8. **Licensing:** code is `AGPL-3.0-only` (keeping MIT notice for `eavs_clc`-derived parts in `LICENSES/eavs_clc-MIT.txt`); compiled tables are CC BY 4.0 while upstream source terms still apply.

## `eavs_clc` Upstream Parity & Native-DDK Migration Mandate

Sibling repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`, HEAD `7150dac`; pre-migration history at `652605c`) has a **two-part rule**:

1. **Keep `eavs_clc` close to upstream:** any code that remains in `eavs_clc` MUST be a clean, minimal PR targeted to `civictechdc/eavs_clc`.
2. **Migrate custom transforms natively into `dad_data`:** replace `pyproject.toml`'s `eavs @ mikewolfd/eavs_clc@b670ddbd07` pin by migrating the 4 `functions/` imports (`eavs.state_topic_metrics`, `eavs.policy_survey`, `eavs.io`, `eavs.fips`), carried-over catalog tables, `moved_rows.csv` (`tools/survey_error_evidence/`), and `wait_times_ingest.py` (`tools/wait_time_poller/README.md`) into native DDK `dad_data`.

## Disjoint 7-Pod Ownership (Shared Context Briefs)

Each pod owns its code seam and matching `docs/context/<area>.md` brief (`<= 250` lines, exact 6 headings per [`docs/DOC_STANDARD.md`](docs/DOC_STANDARD.md)):

| Pod | Context Brief | Owned Surface |
| --- | --- | --- |
| `expert-ingestion` | `docs/context/ingestion.md` | `read.py`, `sources/*` excl. `survey_*`, `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_contracts.py` |
| `expert-answers` | `docs/context/answers.md` | `answers.py`, `answers/checked_answers.csv`, `answers/sources.json`, `answers/limits.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json`, `expected_changes.json`, `scripts/run_check_tests.py`, `tests/test_answers.py`, `tests/test_answer_tables.py`, `tests/test_answer_rules.py`, `tests/test_row_rules.py` |
| `expert-silver-tools` | `docs/context/tools.md` | `tools/**` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`) |
| `expert-site` | `docs/context/site.md` | `site/**` (React 19 + Vite 8 + Express 5 + static build + Playwright E2E + `site/scripts/` + `site/design/` + `site/public/`) |
| `expert-quality-publish` | `docs/context/quality-publish.md` | `publish.py`, `catalog.json`, `publishers.json`, `sources/survey_*`, `answers/assets/**`, `tests/test_publish.py`, `tests/test_survey_rules.py`, `tests/test_odd_survey_numbers.py`, `tests/test_corrections.py`, `tests/test_wrong_rows.py`, `tests/test_survey_oom_parity.py`, `tests/broken_rows.json` |
| `expert-eavs-upstream` | `docs/context/eavs-upstream.md` | Sibling `$HOME/Work/eavs_clc` upstream-PR audits/branches (never push unasked); coordinates `dad_data` migrations via `tk` tickets (`eavs-migration`, `eavs-upstream`) with owning pods |
| `expert-devops-infra` | `docs/context/devops-infra.md` | `.github/workflows/**`, `.github/actions/**`; live GitHub Actions (`gh`) failure triage/repair and cross-repo `/etl-workflow` resource, caching, and artifact-lifetime efficiency audits (routes non-`.github/**` fixes via `tk` `ci`/`refactor`) |

Root repo files (`README.md`, `LICENSE`, `LICENSES/`, `.gitignore`) are stewarded by `verifier-docs` alongside `docs/context/INDEX.md` and `docs/context/TRADEOFFS.md` so 100% of tracked files have a clear owner.

- **Cross-cutting graph explorer:** `expert-graph-explorer` ([`docs/context/graph-explorer.md`](docs/context/graph-explorer.md)) runs pure-CPU `fast-search` / `fast-graph` over public/Ring-0 outputs to surface data/voting irregularities, quality defects, missing links, and candidate insights as `graph-insights` `tk` tickets for owning pods.
- **Cross-table & warehouse harvester:** `expert-harvester` ([`docs/context/warehouse-harvester.md`](docs/context/warehouse-harvester.md)) scans across `dad_data` tables, the 6-catalog public federation (`eavs-clc`, `refspec`, `spicyentities-v2`, `spicygov`, `congressional-tech`, `spicyregs`), and upstream `spicy-docs` (`$HOME/Work/spicy-stack/spicy-docs`: `100` source modules, `spicy_docs_citations`, `spicy_docs_persons`) using read-only DuckDB + `fast-search` to harvest unwired cross-table joins, dark supply, underused RefSpec/v2 spines, orphaned tables, and falsification-gated compound insights as `tk` tickets for owning pods.

## Verification Quick Reference

Full matrix & troubleshooting notes live in [`docs/TEST_PLANNING.md`](docs/TEST_PLANNING.md#6-exact-verification-commands-ci-parity).

```bash
# Root Python & contracts (.github/workflows/check.yml)
uv run ruff check . && uv run ruff format --check . && uv run pytest
uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json
uv run docspec --limits limits.json test-functions --catalog functions
uv run python answers.py --allow-missing

# Dad Site (.github/workflows/site.yml)
(cd site && bun install --frozen-lockfile && npm run typecheck && npm test)
(cd site && npm run build && npm start &) && (cd site && npm run test:e2e)
(cd site && SITE_URL=https://vote.civictechdc.org npm run build:static && npm run test:static)
(cd site && npm run serve:static &) && (cd site && npm run test:e2e:static && npm run test:smoke:static)

# Tools (.github/workflows/tools.yml)
(cd tools/wait_time_poller && npm ci && npm run typecheck && npm test)
(cd tools/voter_panel_partner_kit && uv run --locked pytest)
(cd tools/survey_error_evidence && TMPDIR=/private/tmp uv run --locked pytest)
(cd tools/nc_mail_arrival && uv run --locked pytest)
(cd tools/r2_silver_intake && uv run --locked ruff check . && uv run --locked ruff format --check . && EAVS_REQUIRE_DDK_QUALITY=1 uv run --locked pytest)

# Context briefs audit & release rehearsal
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"
uv run python publish.py   # rehearsal only; writes out/rehearsal
```

Note: on macOS, pass `TMPDIR=/private/tmp` whenever path validators reject `/tmp` symlinks. Always set an explicit `User-Agent` for WAF/CDN endpoints that block default HTTP clients.
