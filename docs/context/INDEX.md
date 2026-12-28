# Shared Actor Context Index (`docs/context/`)

60-second onboarding map for `dad_data`, `site/`, `tools/`, and sibling `eavs_clc`. Read this index, [TRADEOFFS.md](TRADEOFFS.md), and the single matching pod brief *before* editing so you start with verified invariants, seams, and fast checks.

- **Last verified commit:** `8fceea0` (`eavs_clc` `7150dac`) · **Curator:** `verifier-docs`
- **Governing guides:** [Code Style](../CODE_STYLE.md) · [Test Planning](../TEST_PLANNING.md) · [Documentation Standard](../DOC_STANDARD.md) · [Data Guidelines](../DATA_GUIDELINES.md) · [Swarm Mission](SWARM_MISSION.md)
- **Cross-cutting decisions:** [TRADEOFFS.md](TRADEOFFS.md)

## 6 Domain Pod Briefs

| Brief | Pod Owner | Scope | Fastest Check |
| --- | --- | --- | --- |
| [Ingestion](ingestion.md) | `expert-ingestion` | `read.py`, `sources/*` (non-survey), `shared/`, `functions/`, `project.ddk.json` | `uv run pytest tests/test_read.py tests/test_contracts.py` |
| [Answers](answers.md) | `expert-answers` | `answers.py`, `answers/`, `columns.json`, `plain_words.json`, `wording.json`, `scripts/run_check_tests.py` | `uv run pytest tests/test_answers.py tests/test_answer_tables.py tests/test_answer_rules.py tests/test_row_rules.py` |
| [Tools & Silver Intake](tools.md) | `expert-silver-tools` | `tools/**` (`r2_silver_intake`, partner kit, NC mail, survey evidence, wait-time poller) | `cd tools/wait_time_poller && npm run typecheck && npm test` (see brief for 4 Python suites) |
| [Dad Site](site.md) | `expert-site` | `site/**` (React 19, Vite 8, Express 5, static build, Playwright E2E) | `cd site && npm run typecheck && npm test` |
| [Quality & Publish](quality-publish.md) | `expert-quality-publish` | `publish.py`, `catalog.json`, `publishers.json`, `sources/survey_*`, `answers/assets/**`, CI | `uv run pytest tests/test_publish.py tests/test_survey_rules.py tests/test_odd_survey_numbers.py tests/test_corrections.py tests/test_wrong_rows.py` |
| [eavs_clc Upstream Parity](eavs-upstream.md) | `expert-eavs-upstream` | Sibling `$HOME/Work/eavs_clc` parity + native-DDK migration of 4 `functions/` imports & legacy refs | `git -C "$HOME/Work/eavs_clc" status --short` + `pytest` inside `$HOME/Work/eavs_clc` |

## Specialist Briefs

- **Active (seeded):** [Graph Explorer](graph-explorer.md) (`expert-graph-explorer`) — read-only `fast-search` / `fast-graph` discovery of data/voting irregularities, quality defects, missing links, and candidate insights (`graph-insights` tickets).
- **Planned (created by swarm waves):** `juice.md` (`expert-juice`), `steal.md` (`expert-steal`), `archaeology.md` (`expert-archaeologist`), `ticket-triage.md` (`expert-triage`) — audited automatically by `audit_context_briefs.py` once added.

## Shared Cross-Pod Contracts

- `site/src/normalize.ts` & `site/src/data/feeds.json` → owned by `expert-site`, consumed by `tools/wait_time_poller` (CI path filter in `.github/workflows/tools.yml`).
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
