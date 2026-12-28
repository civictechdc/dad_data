# DevOps, CI & ETL Efficiency Pod Brief (`docs/context/devops-infra.md`)

- **Owned paths:** `.github/workflows/**` (`check.yml`, `site.yml`, `survey.yml`, `tools.yml`), `.github/actions/**` (`docspec/action.yml`), and `docs/context/devops-infra.md`; read-only `/etl-workflow` efficiency audits & live GitHub Actions (`gh`) triage repo-wide (routes non-`.github/**` code/SQL/pipeline optimizations via `tk` tickets tagged `ci` / `refactor`)
- **Last verified commit:** `bbbd69b` (2026-12-28)
- **Expert pod:** `expert-devops-infra`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md)

## Mental Model

`expert-devops-infra` owns all GitHub Actions workflows and composite actions under `.github/**`, keeps CI green by triaging broken runs (`gh run list` / `gh run view --log-failed`) and fixing workflow/infra defects directly (or routing root-cause code/SQL bugs to the owning pod), and runs `/etl-workflow` efficiency audits when CI is healthy.
Four workflows gate `dad_data`: `.github/workflows/check.yml` (44L, root Python/DDK/DocSpec), `.github/workflows/survey.yml` (67L, weekly Monday 12:17 UTC 33-target federal survey audit), `.github/workflows/site.yml` (72L, Bun/Node 22/Playwright live + static site), and `.github/workflows/tools.yml` (218L, fail-closed `changes` gate + 5 isolated `tools/*` subprojects).
All four workflows share `permissions: contents: read` and PR-only `concurrency` (`pr-<number>` with `cancel-in-progress: true` on `pull_request`, unique `github.run_id` with `cancel-in-progress: false` on `push`/`schedule`/`workflow_dispatch`).
`.github/actions/docspec/action.yml` (21L) compiles and caches the pinned `docspec-rs` binary (`da0b6ff...`, `CARGO_PROFILE_RELEASE_OPT_LEVEL=1`) used by `check.yml` and `survey.yml`.
Every optimization follows the `etl-workflow` discipline: default to less work, measure mechanism and cost before/after, bound total process memory and temp-disk spills (not just engine pool settings), reuse accepted results when content identity holds, and release disposable intermediates once consumers finish.
Never silence or weaken a CI test, privacy gate, or data-integrity rule to turn a red workflow green.

## Architecture & Key Anchors

- `.github/workflows/check.yml` (44L) — `check` (`timeout-minutes: 15`, cached `uv`, `uv sync --locked`, Ruff, `pytest`, `ddk check project.ddk.json`, `ddk check answers.ddk.json`) and `build` (`timeout-minutes: 45`, cached `uv`, `docspec` composite action, `docspec test-functions`, `uv run pytest -rs tests/test_answers.py tests/test_survey_oom_parity.py`, `answers.py --allow-missing`) on every PR and push to `main`.
- `.github/workflows/survey.yml` (67L) — Monday 12:17 UTC cron + `workflow_dispatch` + path-filtered PRs (incl. transitive `sources/counties.json`, `sources/states.json`, `sources/ct_towns.json`, `shared/**`, `functions/**`); cached `uv`; runs `ddk run project.ddk.json` across 33 `survey_*` targets with `--docspec "$HOME/.cargo/bin/docspec"` and `limits.json` (`timeout-minutes: 45`).
- `.github/workflows/site.yml` (72L) — path-filtered on `site/**`, `answers/assets/**`, and `.github/workflows/site.yml`; caches Bun downloads (`$HOME/.bun/install/cache`, keyed on `site/bun.lock`) and `playwright@1.63.0` + Chromium (`$HOME/.cache/ms-playwright`, `$HOME/.cache/playwright-runner`, always running `playwright install --with-deps chromium` to guarantee OS shared libs and self-heal partial caches); runs `typecheck`, `npm test`, Express `build` + `test:e2e`, and static `build:static` + `test:static` + `test:e2e:static` + `test:smoke:static` (`timeout-minutes: 15`).
- `.github/workflows/tools.yml` (218L) — path-filtered on `tools/**`, `site/src/normalize.ts`, `site/src/data/feeds.json`, and `.github/workflows/tools.yml`; zero-third-party fail-closed `changes` job (`timeout-minutes: 5`, `fetch-depth: 2` on PRs only, `git diff --name-only --no-renames -z HEAD^1 HEAD`) gates 5 isolated jobs with explicit timeouts (`10m` for `wait_time_poller` with `npm` cache, `voter_panel_partner_kit`, `survey_error_evidence`, `nc_mail_arrival`; `20m` for `r2_silver_intake` with `uv` cache + SHA-256-verified DuckDB CLI v2.0.1 & `spatial` cache + `EAVS_REQUIRE_DDK_QUALITY=1`).
- `.github/actions/docspec/action.yml` (21L) — caches `docspec` binary keyed by `da0b6ffcaa9be1aa9d47c3ee73643461ec5fa613-${{ runner.os }}` and adds `$HOME/.cargo/bin` to `GITHUB_PATH`.
- Runtime resource bounds (read-only anchors owned by `expert-ingestion` / `expert-answers`): `limits.json` (8L, `compute_threads: 4`, `memory_bytes: 8589934592` -> DataFusion 4.0 GB `FairSpillPool`) and `answers/limits.json` (8L, `compute_threads: 1`, `memory_bytes: 8589934592`).
- Live CI status (`bbbd69b`, 2026-12-28): scheduled `Check the federal survey` run `52294821662` (job `161726960187`) passed step 25 `survey_traded_rows` and failed at `8m 07s` (exit code `3`) on step 32 `survey_odd_states` (`GroupedHashAggregateStream[3]` spill OOM: `2.9 MB` needed, `2.7 MB` left in `fair(pool_size: 4.0 GB)`), tracked in `seqpedd-6fnn`.

## Invariants & Gotchas

- **Never weaken gates to fix red CI:** If a test, contract check, or `survey_*` rule fails in CI, fix the underlying workflow/infra defect or file/route a root-cause ticket to the owning pod — never drop assertions, widen tolerances, or disable checks.
- **Cross-pod path-filter contracts:** Keep `.github/workflows/tools.yml` triggered on `site/src/normalize.ts` & `site/src/data/feeds.json` (`TRADEOFFS.md` §2), keep `.github/workflows/site.yml` triggered on `answers/assets/**` (`TRADEOFFS.md` §3), and keep `.github/workflows/survey.yml` aligned with transitive `sources/`, `shared/**`, and `functions/**` inputs.
- **Fail-closed `tools.yml` change routing:** Non-PR events (`push` to `main`), missing 2-parent merge commits, `git` failures, empty diffs, `.github/workflows/tools.yml` edits, unmapped `tools/...` paths, and empty matches all emit `true` for all 5 jobs; `--no-renames` ensures moves out of a tool directory still trigger both tools.
- **Non-canceling non-PR concurrency:** Using `github.run_id` outside `pull_request` prevents GitHub Actions pending-queue cancellation during rapid `main` pushes or overlapping manual/scheduled runs.
- **Least-privilege permissions & pinned downloads:** Keep `permissions: contents: read` across workflows, pin third-party actions/binaries (full SHA-256 verification on DuckDB v2.0.1 even on cache self-heal), pass dynamic step outputs through `env:` instead of interpolating inside shell scripts, and never expose secrets or enable paid runners/proxies without explicit user approval.
- **Artifact read-after-write guard:** If any workflow downloads a freshly uploaded GitHub Actions artifact in a later job/step, poll `actions/artifacts/{id}` (`expired == false`) and `/zip` (`302`) first and pass `github-token: ${{ github.token }}`.
- **Workflow edits stay isolated:** Edit `.github/**` and this brief directly; route pipeline/code optimizations in `read.py`, `answers.py`, `sources/`, `tools/**`, or `site/**` to owning pods via `tk` tickets (`ci`, `refactor`).

## DI Seams & Test Surface

- Live CI inspection (read-only): `gh run list --repo civictechdc/dad_data --limit 15` and `gh run view <run-id> --repo civictechdc/dad_data --log-failed`.
- Local YAML + syntax validation: `uv run python -c "import glob, yaml; [yaml.safe_load(open(p)) for p in sorted(glob.glob('.github/**/*.yml', recursive=True))]"`.
- Synthetic `tools.yml` path-filter regression test: extract the inline Python block from `tools.yml` `jobs.changes.steps[1].run` and exercise synthetic cases (`push`, single tool, `normalize.ts`, `feeds.json`, `tools.yml`, unmapped `tools/foo.py`, rename across tools, non-merge checkout, empty diff).
- Workflow parity checks before landing `.github/**` changes: run the affected local verification commands from `AGENTS.md` plus `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Consolidated CI ownership | Single `expert-devops-infra` pod owns all `.github/**` + `/etl-workflow` audits | Splitting `.github/workflows/*.yml` across 3 pods — missed cross-workflow caching, concurrency, and live failure triage | [SWARM_MISSION.md](SWARM_MISSION.md) §2 |
| `docspec-rs` compile opt level | Cached `opt-level=1` binary pinned to `da0b6ff...` | Uncached or `opt-level=3` compiles — ~20m cold compile penalty; re-measure if `survey.yml` CPU runtime becomes bottleneck | `.github/actions/docspec/action.yml` |
| Isolated tool lockfiles in CI | Separate jobs per `tools/*` subproject behind fail-closed inline `python3` `changes` gate in `tools.yml` | Installing `poppler`/`tesseract`/`duckdb`/Playwright in root `check.yml`, or adding a third-party path-filter action | [TRADEOFFS.md](TRADEOFFS.md) §5; `.github/workflows/tools.yml` |
| Real DataFusion pytest coverage | Run `tests/test_answers.py` and `tests/test_survey_oom_parity.py` in `check.yml:build` right after installing `docspec` | Installing `docspec` in `check` job — slows fast lint/unit feedback on PRs | `.github/workflows/check.yml` |
| Self-healing Chromium & DuckDB caches | Re-verify binary/extension presence and always run `playwright install --with-deps chromium` / `duckdb -c "LOAD spatial;"` | Trusting `cache-hit == 'true'` blindly — misses Ubuntu OS libs or corrupted partial caches | `.github/workflows/site.yml`, `.github/workflows/tools.yml` |

## Refactor Backlog

- **P0 — `seqpedd-6fnn` (routed to `expert-quality-publish`):** Fix DataFusion 4.0 GB `FairSpillPool` OOM on step 32 `survey_odd_states` in `sources/survey_odd_states.sql`, then re-verify scheduled/dispatched `survey.yml` run green (last live failure: run `52294821662`).
- **P2 — `sedi8dd-onej` (routed to `expert-answers`):** Eliminate 1,161-scan amplification in `answers.py:write_check_tables`, bound DuckDB memory/spill in `answers.py:wrong_rows`, pool `httpx.Client`, and stream `finished()` SHA-256.
- **P2 — `sedi8dd-2aba` (routed to `expert-quality-publish`):** Pool `httpx.Client` in `publish.py:whole_answer`, reuse single-pass streaming SHA-256 across `publish()`/`replace_file()`/`unexpected_changes()`, and avoid double `read_bytes()` in `unchecked_survey()`.
- **P2 — `sedi8dd-zg6q` (routed to `expert-silver-tools`):** Bound DuckDB memory/temp-spill limits in `build_silver_gold_rollups.py`, `geojson.py`, and `_runner_common.py`, cut 10x `.to_pylist()` full-table materializations, and stream raw-file SHA-256 in `normalize_r2_silver.py`/`normalize_r2_json_and_rescues.py`.
- **P3 — Confirm first warm-cache CI timings for `sedi8dd-5zf6`:** After merge, inspect first PR and `main` push runs across `check.yml`, `site.yml`, `survey.yml`, and `tools.yml` to verify cache hits, zero skipped DataFusion tests in `build`, and `changes` outputs on single-tool PRs.
