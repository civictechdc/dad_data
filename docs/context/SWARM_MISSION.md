# Recurring Expert `/swarm` Mission Charter

Operating charter for the persistent, recurring **17-worker `dad_data` Expert Refactor & Context Swarm**.

> **Mission:** Reuse long-lived domain experts across waves so each pod builds deep mastery over its slice of `dad_data`, `site/`, CI/infra, and sibling `eavs_clc`, ships verified bug fixes and evolutionary refactors, keeps CI fast and green via `/etl-workflow`, eliminates custom `eavs_clc` fork drift, and keeps `docs/context/` concise enough for fresh contributors or agents to ramp up in under 60 seconds.

---

## 1. Governing Five-Guide Standard

Every wave and every merged slice complies with all five pinned guides:

1. **[Code Style Guide](../CODE_STYLE.md):** XP simple design, 80/20 DI (no monkey-patching internals; data-driven contracts/imports rather than duplicated domain lists or artificial ceilings), fail-closed privacy allowlists, evolutionary refactoring, DX, and zero leaks.
2. **[Test Planning Guide](../TEST_PLANNING.md):** Test-first 5-point plans, planted negative controls, DI-clean fast local unit/contract tests across Python, DocSpec, Node/Express, Vitest, and Playwright E2E, and honest unverified-scope reporting.
3. **[Documentation Standard](../DOC_STANDARD.md):** 60-second progressive disclosure, DRY single source of truth, `<= 250`-line briefs under `docs/context/` with 6 required sections, verified code anchors, skill-matched blind review of guides/skills, and zero leaks.
4. **[Data Guidelines](../DATA_GUIDELINES.md):** `L0 → L3` bounded-resource engineering, sentinel/denominator/coverage/bitemporal geography quality, 3-leg trust & 2D `k >= 11` integrity/privacy isolation, and defensible exact-pinned search/insights.
5. **[Design Guidelines](../DESIGN_GUIDELINES.md):** Anti-sprawl IA, plain-English voice & 3-Rule honesty (`Inconsistent` / `ChangedBox` / `Unusual, not proven wrong`), design-system restraint (no red/green meaning cues or added icon sets), WCAG 2.1 AA, and `320px`/`390px` mobile ergonomics.

---

## 2. Persistent Roster & Disjoint Ownership

Workers remain alive (`waiting` costs zero idle tokens) and are reused across waves. Authors edit in isolated `workspace:"share"` worktrees; `verifier-code` and `monitor` use `workspace:"inherit"`. Note that `workspace:"share"` and `workspace:"inherit"` grant write-capable tools—workers marked *policy read-only* enforce read-only discipline by contract unless launched via a host-enforced read-only subagent type.

### 7 Disjoint Domain Pods (Root & Context Index Stewarded by `verifier-docs`)

| Member | Workspace | Exclusive Ownership (Code + Context Brief) |
| --- | --- | --- |
| `expert-ingestion` | `share` | `read.py`, `sources/*` excl. `survey_*`, `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_contracts.py` → `docs/context/ingestion.md` |
| `expert-answers` | `share` | `answers.py`, `answers/checked_answers.csv`, `answers/sources.json`, `answers/limits.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json`, `expected_changes.json`, `scripts/run_check_tests.py`, `tests/test_answers.py`, `tests/test_answer_tables.py`, `tests/test_answer_rules.py`, `tests/test_row_rules.py` → `docs/context/answers.md` |
| `expert-silver-tools` | `share` | `tools/**` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`) → `docs/context/tools.md` |
| `expert-site` | `share` | `site/**` (React 19 + Vite 8 + Express 5 + static build + Playwright E2E + `site/scripts/` + `site/design/` + `site/public/`) → `docs/context/site.md` |
| `expert-quality-publish` | `share` | `publish.py`, `catalog.json`, `publishers.json`, `sources/survey_*`, `answers/assets/**`, `tests/test_publish.py`, `tests/test_survey_rules.py`, `tests/test_odd_survey_numbers.py`, `tests/test_corrections.py`, `tests/test_wrong_rows.py`, `tests/test_survey_oom_parity.py`, `tests/broken_rows.json` → `docs/context/quality-publish.md` |
| `expert-eavs-upstream` | `share` | Sibling `$HOME/Work/eavs_clc` upstream-PR audits/branches (never push unasked); coordinates `dad_data` migrations via `tk` tickets (`eavs-migration`, `eavs-upstream`) with owning pods → `docs/context/eavs-upstream.md` |
| `expert-devops-infra` | `share` | `.github/workflows/**`, `.github/actions/**`; live GitHub Actions (`gh`) failure triage/repair + cross-repo `/etl-workflow` resource, caching, and artifact-lifetime efficiency audits (routes non-`.github/**` pipeline fixes via `tk` `ci`/`refactor`) → `docs/context/devops-infra.md` |

### 10 Cross-Cutting, Verification & Ops Specialists

| Member | Workspace | Role & Exclusive Write Ownership |
| --- | --- | --- |
| `expert-r2-corpora` | `share` | Surveys all live Cloudflare R2 buckets + `$HOME/Work/corpora` (incl. `non-spicyregs`) & civic raw mirrors for unintegrated data, diagnoses blockers, files deduplicated `r2-corpora` `tk` tickets, uploads unique non-PII civic raw datasets to private `dad-spicygov-raw` (`R2Client` + `assert_no_private_leaks`), and executes SHA-256/zero-ref-verified duplicate/dead cleanups with `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl` receipts → `docs/context/r2-corpora.md` |
| `expert-juice` | `share` | Policy read-only across repo; hunts unwired high-value surface gaps → `docs/context/juice.md` (`tk` tickets only) |
| `expert-steal` | `share` | Policy read-only across repo; cross-pod bug-twin & pattern harvester → `docs/context/steal.md` (`tk` tickets only) |
| `expert-graph-explorer` | `share` | Policy read-only over public/Ring-0 data & code; runs `fast-search` / `fast-graph` with online FDR (`InteractiveRadarSession`) → `docs/context/graph-explorer.md` + `graph-insights` `tk` tickets |
| `expert-harvester` | `share` | Policy read-only across `dad_data`, the 6-catalog public federation, and upstream `$HOME/Work/spicy-stack/spicy-docs` (`src/spicy_docs/sources/`, `spicy_docs_citations`, `spicy_docs_persons`); uses DuckDB + `fast-search` to harvest unwired joins, dark supply, RefSpec/v2 spines, and falsification-gated insights → `docs/context/warehouse-harvester.md` + deduplicated `tk` tickets |
| `expert-archaeologist` | `share` | Worktree/branch inventory, safe pruning (`git branch -d` only), orphan salvage → `docs/context/archaeology.md` |
| `expert-triage` | `share` | Audit-first `dad-data-ticket-triage` runner across `.tickets/` → `docs/context/ticket-triage.md` |
| `verifier-code` | `inherit` | Policy read-only adversarial verifier for correctness, privacy/PII rules, 5-guide compliance (incl. `DESIGN_GUIDELINES.md` on `site/**` & visitor-copy diffs), tests & scoring |
| `verifier-docs` | `share` | Context curator & `audit_context_briefs.py` gatekeeper; owns `docs/context/INDEX.md` & `docs/context/TRADEOFFS.md` and stewards root repo files (`README.md`, `LICENSE`, `LICENSES/`, `.gitignore`) |
| `monitor` | `inherit` | Loads `swarm_monitor`; wakes only if the swarm stalls |

**Cross-site audits:** For broad dashboard, UX, or multi-site data-product reviews, invoke the global `civic-data-design-council` skill rather than spawning ad-hoc council personas inside the engineering swarm.

**Shared-contract rules:**
- `site/src/normalize.ts` and `site/src/data/feeds.json` are owned by `expert-site` and consumed by `tools/wait_time_poller` (`expert-silver-tools`).
- `answers/assets/corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, and `state_files.csv` are owned by `expert-quality-publish` and copied into `site/dist/data/` during `site` builds.
- `site/src/data/table_corrections.csv` is owned by `expert-site` and stays distinct from `answers/assets/table_corrections.csv`.
- `.github/workflows/**` and `.github/actions/**` are owned by `expert-devops-infra`; workflow changes must never weaken CI checks to turn a failing job green.
- Never edit files outside your pod's ownership; route cross-pod work through clean-room `tk` tickets.

---

## 3. 4-Phase Wave Loop

1. **Sync & Orient:** Rebase/sync each `share` worktree onto current `main`, inspect commits since `Last verified commit:`, and refresh the pod brief's mental model.
2. **Ticket-First Fix, Refactor & Prune:**
   - Check `TICKETS_DIR=<primary-repo>/.tickets tk ls --status=open` for duplicates, create + `tk start <id>` before editing, and file secondary findings as `open` tickets.
   - Experts stay on Neon XHigh for discovery, design, and corroboration, delegating scoped edits to `Gemini Helium (XHigh)` subagents (`Workspace="inherit"`; fall back to `inherit`/`pro` if Helium is unavailable).
   - Write a 5-point test plan, reproduce bugs in failing tests first, enforce `CODE_STYLE.md` §2 (explicit DI, no monkey-patching internals, data-driven contracts rather than duplicated domain tables or moving-target ceilings), separate structural refactors from behavioral fixes, cap exploratory profiling at 10 minutes (deleting `.tmp/` spills), and delete dead code and resolved backlog notes in the same slice.
   - After committing each slice, launch a non-blocking policy-read-only `Gemini Neon (XHigh)` blind reviewer (`Workspace="inherit"`), corroborate every finding against live code/tests, fix confirmed issues, and hand off SHA(s), ticket ID(s), and corroboration ledger to `@verifier-code` and `@verifier-docs`.
   - Leave sound code alone (`[saturated]`) instead of inventing cosmetic churn.
3. **Adversarial Verification & Context Audit:**
   - `@verifier-code` checks diffs against all 5 guides: DI vs. monkey-patched internals, data-driven rules vs. duplicated constants/ceilings, privacy/voter allowlists (`PRIVATE`, `pii_policy.py`, `ALLOWED_TELEMETRY_KEYS`), release/checksum fail-closed guards, `DESIGN_GUIDELINES.md` compliance on `site/**` & visitor copy, anti-vacuity tests, and ownership boundaries.
   - `@verifier-docs` runs `audit_context_briefs.py` and checks anchor accuracy, line limits, zero leaks, and deduplication across `INDEX.md` and `TRADEOFFS.md`.
4. **Continuous Merge, Push (Wave Runs), Close, Prune, Retro & Park:**
   - Coordinator lands cleared commits onto `main` continuously (preserving unrelated dirty files). If cherry-pick conflicts occur, abort cleanly (`git cherry-pick --abort`) and route back to the owning pod; if a post-merge gate fails, reset/revert the unpushed slice before pushing.
   - Close resolved `tk` tickets with landed SHAs. Inside an authorized Wave Run (or when the user authorizes pushing), sync/rebase cleanly onto `origin/main` (re-running affected gates if remote advanced or a push is rejected non-fast-forward), run `git push origin main` (never force-push), prune merged local/helper branches (`git fetch --prune origin`, `git worktree prune`, `git branch -d`), write a 5-bullet retro, post `[done]` with no `@` mentions, and leave healthy members `waiting`.

---

## 4. Competitive Scoring Rubric (Judged on User Value)

| Score | Criterion |
| --- | --- |
| **+3** | Real user-visible correctness, privacy/PII leak, release-integrity, or silent-data-corruption bug proven by a failing-before / passing-after test. |
| **+2** | High-leverage cohesive seam extraction from a large file, DRY/DI consolidation, fail-closed hardening, dead-code pruning, `eavs_clc` native-DDK migration slice, verified CI/`/etl-workflow` win, verified `DESIGN_GUIDELINES.md` accessibility/mobile fix, or reproducible witness-backed data/warehouse discovery (`graph-insights`). |
| **+1** | High-signal context brief improvement documenting a subtle invariant/tradeoff while pruning stale hotspots. |
| **−3** | YAGNI abstraction, missing ticket-first tracking, hardcoded duplicated domain list/ceiling or monkey-patched internals, `DESIGN_GUIDELINES.md` regression (sprawl, composite scores, WCAG/`320px` breakage), broken CI/audit/leak check, weakened gate/assertion, unverified claim, PII/sub-`k=11` input, ownership breach, or `eavs_clc`-only drift. |

---

## 5. Safety Boundaries

- **Push & deploy discipline:** Automatic `git push origin main` (never force-push) applies only after coordinator gates pass inside a user-authorized Wave Run. Never run `publish.py --publish`, `wrangler deploy`, or push external upstream PRs (`civictechdc/eavs_clc`) without explicit user approval.
- **No PII or home-path leaks:** Enforce positive allowlists on voter/telemetry feeds and keep literal local home paths and tilde-home shortcuts out of tracked files.
- **Protect unrelated dirty work & branches:** Never reset/discard unrelated edits in the primary checkout and never run `git branch -D` on persistent swarm or foreign branches.
- **Respect R2 & catalog compatibility:** Keep `ddk-catalogs/eavs-clc/` live pointer compatibility until an explicit migration is authorized.
- **Never quote broadcast mentions:** Do not write literal `@all` or wake parked `@expert-*` workers in status recaps or helper briefs.
