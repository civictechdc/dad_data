# Shared Actor Context Index (`docs/context/`)

60-second onboarding map for `dad_data`, `site/`, `tools/`, and sibling `eavs_clc`. Read this index, [TRADEOFFS.md](TRADEOFFS.md), and the single matching pod brief *before* editing so you start with verified invariants, seams, and fast checks.

- **Last verified commit:** `8b31d4b` (2026-12-29; `eavs_clc` `7150dac`) · **Curator:** `verifier-docs`
- **Governing guides:** [Code Style](../CODE_STYLE.md) · [Test Planning](../TEST_PLANNING.md) · [Documentation Standard](../DOC_STANDARD.md) · [Data Guidelines](../DATA_GUIDELINES.md) · [Epistemic Methodology](../EPISTEMIC_METHODOLOGY.md) · [Design Guidelines](../DESIGN_GUIDELINES.md) · [Swarm Mission](SWARM_MISSION.md)
- **Cross-cutting decisions:** [TRADEOFFS.md](TRADEOFFS.md)

## 7 Domain Pod Briefs

| Brief | Pod Owner | Scope | Fastest Check |
| --- | --- | --- | --- |
| [Ingestion](ingestion.md) | `expert-ingestion` | `read.py`, `sources/*` (non-survey, `203` JSON), `shared/`, `functions/`, `project.ddk.json` (`279` artifacts) | `uv run pytest tests/test_read.py tests/test_read_privacy.py tests/test_contracts.py tests/test_midterm_votes.py` |
| [Answers](answers.md) | `expert-answers` | `answers.py` (`998L`), `answers/` (`51` contracts), `columns.json`, `plain_words.json`, `wording.json`, `scripts/run_check_tests.py` | `uv run pytest tests/test_answers.py tests/test_answer_tables.py tests/test_answer_rules.py tests/test_row_rules.py tests/test_wave_s2s3_stitch.py` |
| [Tools & Silver Intake](tools.md) | `expert-silver-tools` | `tools/**` (`r2_silver_intake`, `panel_k11_rollups`, partner kit, NC mail, survey evidence, wait-time poller) | `cd tools/wait_time_poller && npm run typecheck && npm test` (see brief for Python suites) |
| [Dad Site](site.md) | `expert-site` | `site/**` (React 19, Vite 8, Express 5, static build, Playwright E2E) | `cd site && npm run typecheck && npm test` |
| [Quality & Publish](quality-publish.md) | `expert-quality-publish` | `publish.py`, `catalog_links.py`, `catalog.json` (`4` peers), `publishers.json`, `sources/survey_*`, `answers/assets/**` | `uv run pytest tests/test_publish.py tests/test_catalog_links.py tests/test_survey_rules.py tests/test_midterm_votes.py` |
| [eavs_clc Upstream Parity](eavs-upstream.md) | `expert-eavs-upstream` | Sibling `$HOME/Work/eavs_clc` upstream PRs (`0` `eavs` imports remain in `dad_data`; `pyproject.toml` pin dropped) | `git -C "$HOME/Work/eavs_clc" status --short` + `pytest` inside `$HOME/Work/eavs_clc` |
| [DevOps, CI & ETL Efficiency](devops-infra.md) | `expert-devops-infra` | `.github/workflows/**`, `.github/actions/**`, live CI failure triage, `/etl-workflow` efficiency audits | `gh run list --repo civictechdc/dad_data --limit 10` |

## 7 Active Specialist Briefs

| Brief | Specialist | Scope | Fastest Check |
| --- | --- | --- | --- |
| [R2 & Local Corpora](r2-corpora.md) | `expert-r2-corpora` | Live R2 buckets (12) + `$HOME/Work/corpora` survey, dry-run dedup/promotion receipts, staged Wave 4C mirrors, cross-repo delete freeze | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Graph Explorer](graph-explorer.md) | `expert-graph-explorer` | Read-only pure-CPU `fast-search` / `fast-graph` Ring-0 scans (`graph-insights` tickets) | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Warehouse Harvester](warehouse-harvester.md) | `expert-harvester` | Read-only cross-table, 6-catalog warehouse & `spicy-docs` (`sources/` + `citations` + `persons`) harvester (`tk` tickets) | `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py` |
| [Juice Audit](juice.md) | `expert-juice` | Read-only end-to-end unwired surface & dark-value audits (`site/`, contracts, Workers) | `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"` |
| [Steal & Bug Twins](steal.md) | `expert-steal` | Read-only cross-pod bug-twin harvests from proven fixes + CPU micro-probes | `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"` |
| [Archaeology](archaeology.md) | `expert-archaeologist` | Read-only branch, worktree, salvage, and transitive dead-code forensics | `git worktree list && git branch -a -vv && git stash list` |
| [Ticket Triage](ticket-triage.md) | `expert-triage` | Audit-first pure-stdlib `tk_cluster.py` backlog clustering, seam & hygiene audits | `python3 -S -B -m unittest discover -s .agents/skills/dad-data-ticket-triage/scripts -p 'test_*.py' -v` |

## Wave 1–3 Verified Landings (`origin/main@8b31d4b`)

- **Archive safety & Wave 1B dry-runs (`1ff5ee6..1b7f47b`):** Unified `archive_safety.py`, `raw_disposition_taxonomy.py`, `tar_cvr_recovery.py`, and `private_silver_promotion.py` (`6` promote candidates, `248` canonical dup groups / `1.35 GiB`, `11` mislabeled collision holds, `374` manifest drift; `0` live mutations; `dd-h5wc`/`dd-qib7` closed).
- **Privacy panels, live wait-times & survey baselines (`52bf9e4..da3a9df`):** Standalone `tools/panel_k11_rollups/` (`7` Ring-1 `k>=11` rollups), `site/src/server/wait-times.ts` `GET /latest` standby consumer (`dd-oddw` closed), AL 2014 + TX/WY `midterm_votes.csv` repair (`sege0dd-2vca` closed), `all_precincts_reported`/`enr_all_precincts_reported` ALL-row conjunction (`dwg-s565` closed), and `wave_d_selective_backfill.py` (`dd-mpud` unblocked).
- **Curated Silver, Manski CD-ZCTA, LegiScan & federated mirrors (`d517893..213fd59`):** `264` `sources/*.json` + `51` `answers/contracts/*.json`, `7` curated non-PDF Silver rollups, block-VAP `cd_zcta_manski_bounds` + 5-territory delegates, `state_election_legislation` (LegiScan), FEC/IRS/`federal_voting_judges_summary` (FJC/SCDB), CISA `.gov`/OpenStates, prose-only citation bridge, EAC NOC/ECO + 2026 EAVS crosswalk + RefSpec anchors; `28` mirrors (`6.88 MiB`) staged locally for Wave 4C authorized upload.
- **Multi-peer federation & spine graph (`bee2af4..50317f1`):** `catalog.json:peers` wired across `4` peers (`spicyentities`, `refspec`, `spicygov`, `congressional-tech`) with `source_when` support, `25` local links, `12` concepts, and `stage_reconciliation_county` (`dd-d4js`/`seh0dd-nynu` closed).
- **Ratchet & sibling routing:** Watch `site/src/server/types.ts` (`1,003L`, newly over cap), `answers.py` (`998L`), `reconcile_raw_archive.py` (`989L`); `dd-agec` routed -> `spicy-stack` `ss-jo9y`, `dd-mu9e` routed -> `fast-silicon`, `dd-wy4b` deferred on Mike's PR scope.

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
