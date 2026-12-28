# DevOps, CI & ETL Efficiency Pod Brief (`docs/context/devops-infra.md`)

- **Owned paths:** `.github/workflows/**` (`check.yml`, `site.yml`, `survey.yml`, `tools.yml`), `.github/actions/**` (`docspec/action.yml`), and `docs/context/devops-infra.md`; read-only `/etl-workflow` efficiency audits & live GitHub Actions (`gh`) triage repo-wide (routes non-`.github/**` code/SQL/pipeline optimizations via `tk` tickets tagged `ci` / `refactor`)
- **Last verified commit:** `ae0095a` (2026-12-28)
- **Expert pod:** `expert-devops-infra`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md)

## Mental Model

`expert-devops-infra` owns all GitHub Actions workflows and composite actions under `.github/**`, keeps CI green by triaging broken runs (`gh run list` / `gh run view --log-failed`) and fixing workflow/infra defects directly (or routing root-cause code/SQL bugs to the owning pod), and runs `/etl-workflow` efficiency audits when CI is healthy.
Four workflows gate `dad_data`: `.github/workflows/check.yml` (30L, root Python/DDK/DocSpec), `.github/workflows/survey.yml` (56L, weekly Monday 12:17 UTC 33-target federal survey audit), `.github/workflows/site.yml` (46L, Bun/Node 22/Playwright live + static site), and `.github/workflows/tools.yml` (83L, 5 isolated `tools/*` subprojects).
`.github/actions/docspec/action.yml` (21L) compiles and caches the pinned `docspec-rs` binary (`da0b6ff...`, `CARGO_PROFILE_RELEASE_OPT_LEVEL=1`) used by `check.yml` and `survey.yml`.
Every optimization follows the `etl-workflow` discipline: default to less work, measure mechanism and cost before/after, bound total process memory and temp-disk spills (not just engine pool settings), reuse accepted results when content identity holds, and release disposable intermediates once consumers finish.
Never silence or weaken a CI test, privacy gate, or data-integrity rule to turn a red workflow green.

## Architecture & Key Anchors

- `.github/workflows/check.yml` (30L) — runs `check` (`uv sync --locked`, Ruff, `pytest`, `ddk check project.ddk.json`, `ddk check answers.ddk.json`) and `build` (45m timeout, `docspec` composite action, `docspec test-functions`, `answers.py --allow-missing`) on every PR and push to `main`.
- `.github/workflows/survey.yml` (56L) — Monday 12:17 UTC cron + `workflow_dispatch` + path-filtered PRs; runs `ddk run project.ddk.json` across 33 `survey_*` targets with `limits.json` (45m timeout).
- `.github/workflows/site.yml` (46L) — path-filtered on `site/**` and `answers/assets/**`; installs Bun deps + `playwright@1.63.0` + Chromium, runs `typecheck`, `npm test`, Express `build` + `test:e2e`, and static `build:static` + `test:static` + `test:e2e:static` + `test:smoke:static` (15m timeout).
- `.github/workflows/tools.yml` (83L) — path-filtered on `tools/**`, `site/src/normalize.ts`, and `site/src/data/feeds.json`; runs 5 parallel jobs (`wait_time_poller`, `voter_panel_partner_kit`, `survey_error_evidence`, `nc_mail_arrival`, and `r2_silver_intake` with `poppler-utils`/`tesseract-ocr`/`qpdf`/`duckdb` v2.0.1 + `EAVS_REQUIRE_DDK_QUALITY=1`).
- `.github/actions/docspec/action.yml` (21L) — caches `docspec` binary keyed by `da0b6ffcaa9be1aa9d47c3ee73643461ec5fa613-${{ runner.os }}` and adds `$HOME/.cargo/bin` to `GITHUB_PATH`.
- Runtime resource bounds (read-only anchors owned by `expert-ingestion` / `expert-answers`): `limits.json` (8L, `compute_threads: 4`, `memory_bytes: 8589934592` -> DataFusion 4.0 GB `FairSpillPool`) and `answers/limits.json` (8L, `compute_threads: 1`, `memory_bytes: 8589934592`).

## Invariants & Gotchas

- **Never weaken gates to fix red CI:** If a test, contract check, or `survey_*` rule fails in CI, fix the underlying workflow/infra defect or file/route a root-cause ticket to the owning pod — never drop assertions, widen tolerances, or disable checks.
- **Cross-pod path-filter contracts:** Keep `.github/workflows/tools.yml` triggered on `site/src/normalize.ts` & `site/src/data/feeds.json` (`TRADEOFFS.md` §2), keep `.github/workflows/site.yml` triggered on `answers/assets/**` (`TRADEOFFS.md` §3), and keep `.github/workflows/survey.yml` aligned with transitive `sources/` inputs.
- **Least-privilege permissions & pinned downloads:** Keep `permissions: contents: read` across workflows, pin third-party actions/binaries (SHA-256 verification like `tools.yml` DuckDB v2.0.1), and never expose secrets or enable paid runners/proxies without explicit user approval.
- **Artifact read-after-write guard:** If any workflow downloads a freshly uploaded GitHub Actions artifact in a later job/step, poll `actions/artifacts/{id}` (`expired == false`) and `/zip` (`302`) first and pass `github-token: ${{ github.token }}`.
- **ETL bounded-resource & cache-identity discipline (`/etl-workflow`):** Bind reuse keys strictly to content/lockfile/pin hashes (never bare branch names or mutable timestamps), separate logical vs. physical I/O and RSS vs. DataFusion pool limits, and ensure background servers (`npm start &`, `npm run serve:static &`) and temp spill directories have explicit readiness and cleanup bounds.
- **Workflow edits stay isolated:** Edit `.github/**` and this brief directly; route pipeline/code optimizations in `read.py`, `answers.py`, `sources/`, `tools/**`, or `site/**` to owning pods via `tk` tickets (`ci`, `refactor`).

## DI Seams & Test Surface

- Live CI inspection (read-only): `gh run list --repo civictechdc/dad_data --limit 15` and `gh run view <run-id> --repo civictechdc/dad_data --log-failed`.
- Local YAML + syntax validation: `python3 -c "import glob, yaml; [yaml.safe_load(open(p)) for p in glob.glob('.github/**/*.yml', recursive=True)]"` (via `uv run python` if PyYAML is installed in `.venv`).
- Workflow parity checks before landing `.github/**` changes: run the affected local verification commands from `AGENTS.md` plus `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Consolidated CI ownership | Single `expert-devops-infra` pod owns all `.github/**` + `/etl-workflow` audits | Splitting `.github/workflows/*.yml` across 3 pods — missed cross-workflow caching, concurrency, and live failure triage | [SWARM_MISSION.md](SWARM_MISSION.md) §2 |
| `docspec-rs` compile opt level | Cached `opt-level=1` binary pinned to `da0b6ff...` | Uncached or `opt-level=3` compiles — ~20m cold compile penalty; re-measure if `survey.yml` CPU runtime becomes bottleneck | `.github/actions/docspec/action.yml` |
| Isolated tool lockfiles in CI | Separate jobs per `tools/*` subproject in `tools.yml` | Installing `poppler`/`tesseract`/`duckdb`/Playwright in root `check.yml` — bloats every root PR | [TRADEOFFS.md](TRADEOFFS.md) §5 |

## Refactor Backlog

- **P1 — Add PR `concurrency` cancel-in-progress & `uv` caching across workflows (`check.yml`, `site.yml`, `tools.yml`, `survey.yml`):** Rapid pushes currently run duplicate 45m `check.yml` `build` jobs and re-download Python wheels on every run (`enable-cache: true` on `astral-sh/setup-uv@v6`).
- **P1 — Close `docspec` test-skip gap in `check.yml`:** `check` runs `uv run pytest` without `docspec` (silently skipping real DataFusion parity tests in `tests/test_answers.py` and `tests/test_survey_oom_parity.py`), while `build` installs `docspec` without running `pytest`.
- **P2 — Cache Playwright/Chromium in `site.yml` and DuckDB CLI + per-tool path filtering in `tools.yml`:** `site.yml` re-installs `playwright@1.63.0` + Chromium every run; `tools.yml` re-downloads DuckDB v2.0.1 + `spatial` and runs all 5 tool jobs on any edit under `tools/**`.
- **P2 — Complete `survey.yml` `pull_request.paths` & add job `timeout-minutes`:** Add missing transitive inputs (`sources/counties.json`, `sources/states.json`) to `survey.yml` and add explicit `timeout-minutes` to `check.yml:check` and all 5 `tools.yml` jobs.
- **P2 — `/etl-workflow` cross-repo efficiency sweep:** Audit redundant full-table scans, repeated Parquet/CSV hashes, unpooled HTTP preflights, and unbounded DuckDB temp spills across `answers.py`, `publish.py`, and `tools/r2_silver_intake/` (filing measured `ci`/`refactor` `tk` tickets for owning pods).
