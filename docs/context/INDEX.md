# Shared Actor Context Index (`docs/context/`)

60-second onboarding map for `dad_data`, `site/`, `tools/`, and sibling `eavs_clc`. Read this index, [TRADEOFFS.md](TRADEOFFS.md), and the single matching pod brief *before* editing so you start with verified invariants, seams, and fast checks.

- **Last verified commit:** `17f101c` (2026-12-28; `eavs_clc` `7150dac`) · **Curator:** `verifier-docs`
- **Governing guides:** [Code Style](../CODE_STYLE.md) · [Test Planning](../TEST_PLANNING.md) · [Documentation Standard](../DOC_STANDARD.md) · [Data Guidelines](../DATA_GUIDELINES.md) · [Epistemic Methodology](../EPISTEMIC_METHODOLOGY.md) · [Design Guidelines](../DESIGN_GUIDELINES.md) · [Swarm Mission](SWARM_MISSION.md)
- **Cross-cutting decisions:** [TRADEOFFS.md](TRADEOFFS.md)

## 7 Domain Pod Briefs

| Brief | Pod Owner | Scope | Fastest Check |
| --- | --- | --- | --- |
| [Ingestion](ingestion.md) | `expert-ingestion` | `read.py`, `sources/*` (non-survey), `shared/`, `functions/`, `project.ddk.json` | `uv run pytest tests/test_read.py tests/test_read_privacy.py tests/test_contracts.py tests/test_eric_membership.py` |
| [Answers](answers.md) | `expert-answers` | `answers.py`, `answers/`, `columns.json`, `plain_words.json`, `wording.json`, `scripts/run_check_tests.py` | `uv run pytest tests/test_answers.py tests/test_answer_tables.py tests/test_answer_rules.py tests/test_row_rules.py tests/test_known_errors.py` |
| [Tools & Silver Intake](tools.md) | `expert-silver-tools` | `tools/**` (`r2_silver_intake`, partner kit, NC mail, survey evidence, wait-time poller) | `cd tools/wait_time_poller && npm run typecheck && npm test` (see brief for 4 Python suites) |
| [Dad Site](site.md) | `expert-site` | `site/**` (React 19, Vite 8, Express 5, static build, Playwright E2E) | `cd site && npm run typecheck && npm test` |
| [Quality & Publish](quality-publish.md) | `expert-quality-publish` | `publish.py`, `catalog_links.py`, `catalog.json`, `publishers.json`, `sources/survey_*`, `answers/assets/**` | `uv run pytest tests/test_publish.py tests/test_catalog_links.py tests/test_survey_rules.py tests/test_odd_survey_numbers.py tests/test_corrections.py tests/test_wrong_rows.py tests/test_survey_oom_parity.py` |
| [eavs_clc Upstream Parity](eavs-upstream.md) | `expert-eavs-upstream` | Sibling `$HOME/Work/eavs_clc` parity + native-DDK migration of 3 remaining `functions/` imports & `answers.py:asset_file` | `git -C "$HOME/Work/eavs_clc" status --short` + `pytest` inside `$HOME/Work/eavs_clc` |
| [DevOps, CI & ETL Efficiency](devops-infra.md) | `expert-devops-infra` | `.github/workflows/**`, `.github/actions/**`, live CI failure triage, `/etl-workflow` efficiency audits | `gh run list --repo civictechdc/dad_data --limit 10` |

## 7 Active Specialist Briefs

| Brief | Specialist | Scope | Fastest Check |
| --- | --- | --- | --- |
| [R2 & Local Corpora](r2-corpora.md) | `expert-r2-corpora` | Live R2 buckets (12) + `$HOME/Work/corpora` (+ `non-spicyregs`) survey, safe private-R2 archival, verified duplicate/dead cleanup, & unintegrated-data tickets | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Graph Explorer](graph-explorer.md) | `expert-graph-explorer` | Read-only pure-CPU `fast-search` / `fast-graph` Ring-0 scans (`graph-insights` tickets) | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Warehouse Harvester](warehouse-harvester.md) | `expert-harvester` | Read-only cross-table, 6-catalog warehouse & `spicy-docs` (`sources/` + `citations` + `persons`) harvester (`tk` tickets) | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Juice Audit](juice.md) | `expert-juice` | Read-only end-to-end unwired surface & dark-value audits (`site/`, contracts, Workers) | `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"` |
| [Steal & Bug Twins](steal.md) | `expert-steal` | Read-only cross-pod bug-twin harvests from proven fixes + CPU micro-probes | `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"` |
| [Archaeology](archaeology.md) | `expert-archaeologist` | Read-only branch, worktree, salvage, and transitive dead-code forensics | `git worktree list && git branch -a -vv && git stash list` |
| [Ticket Triage](ticket-triage.md) | `expert-triage` | Audit-first pure-stdlib `tk_cluster.py` backlog clustering, seam & hygiene audits | `python3 -S -B -m unittest discover -s .agents/skills/dad-data-ticket-triage/scripts -p 'test_*.py' -v` |

## Wave 2 Verified Landings (`bbbd69b..17f101c`)

- **CI & caches (`efe1e4f`):** PR-only concurrency across all 4 workflows, `uv`/Bun/Playwright caches, `check.yml` (`build` job) DataFusion pytest coverage, `survey.yml` transitive paths, and fail-closed `tools.yml` `changes` gate + self-healing DuckDB `spatial` cache.
- **Native `eavs` migration (`0b82edf..cd475b8`):** `functions/eric_membership/` (`functions/eric_membership/rules.py` 418L, `eric_membership_timeline.csv` 38L, `tests/test_eric_membership.py` 669L) migrated off `eavs.policy_survey` (3 `eavs` imports remain in `functions/`).
- **Site search UX (`0a9293c..7094dfa`):** Extracted `site/src/server/search-index.ts` (81L; `site/src/server/data-service.ts` 3,422L -> 3,381L), indexing 436 districts + all 9 topics with Stage-0 exact pinning (`site/src/server/search.ts` 576L, `site/src/server/search.test.ts` wired in `site/package.json`).
- **NC mail privacy & ZIP guards (`cc5b361..80a553a`):** Carved `tools/nc_mail_arrival/suppression.py` (678L) and `tools/nc_mail_arrival/zip_filters.py` (35L; `reingest_nc_mail_dates.py` 1,763L -> 1,388L), closing `k >= 11` residual/derived/cure leaks, enforcing `threshold >= 11`, and skipping AppleDouble ZIP forks.
- **Errata placement (`fb40fb5..82c0309`):** `answers/tables/known_errors.sql` (140L) + `{state,county,office}_errors.sql` de-escalate 10 false WI/ME statewide cycles and map PLACE/mixed-place municipal boards to canonical 2022 counties (`tests/test_known_errors.py` 894L).
- **Survey OOM fix (`17f101c`):** `sources/survey_odd_states.sql` (563L) cuts DataFusion 4 GB `FairSpillPool` peak to 1,903 MiB (`156/156` parity; 74/74 `survey.yml` DAG green; `tests/test_survey_oom_parity.py` 964L).

## Shared Cross-Pod Contracts

- `site/src/normalize.ts` & `site/src/data/feeds.json` → owned by `expert-site`, consumed by `tools/wait_time_poller` (fail-closed CI gate in `.github/workflows/tools.yml`).
- `answers/assets/{corrections,upstream_errata,check_tests,state_files}.csv` → owned by `expert-quality-publish`, copied into `site/dist/data/` during `site` build (`site/package.json`).
- `site/src/data/table_corrections.csv` (1,140L) ≠ `answers/assets/table_corrections.csv` (93L).

## Repo-Wide Gates

- Brief audit: `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py`
- Python lint/contracts: `uv run ruff check . && uv run ruff format --check . && uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json`
- Full Python tests: `uv run pytest` (root); subpackages under `tools/*` use their own lockfiles (`--locked`).

## How to Use This Folder

1. Read `INDEX.md` + `TRADEOFFS.md` (~60s).
2. Read the single pod brief covering your target directory before editing.
3. Update the brief's `Last verified commit:` and prune resolved items from `## Refactor Backlog` in the same change.
