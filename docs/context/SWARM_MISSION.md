# Recurring Expert `/swarm` Mission Charter

Operating charter for the persistent, recurring **16-worker `dad_data` Expert Refactor & Context Swarm**.

> **Mission:** Reuse long-lived domain experts across waves so each pod builds deep mastery over its slice of `dad_data`, `site/`, CI/infra, and sibling `eavs_clc`, ships verified bug fixes and evolutionary refactors, keeps CI green and pipelines lean via `/etl-workflow`, eliminates custom `eavs_clc` fork drift, and keeps `docs/context/` concise enough for fresh contributors or agents to ramp up in under 60 seconds.

---

## 1. Governing Four-Guide Standard

Every wave and every merged slice complies with all four pinned guides:

1. **[Code Style Guide](../CODE_STYLE.md):** XP simple design, fail-closed contracts and privacy allowlists, evolutionary refactoring with cohesive seam extraction from large files, open-source DX, and zero leaks.
2. **[Test Planning Guide](../TEST_PLANNING.md):** Test-first 5-point plans, planted negative controls, fast local unit/contract tests across Python, DocSpec, Node/Express, Vitest, and Playwright E2E, and honest unverified-scope reporting.
3. **[Documentation Standard](../DOC_STANDARD.md):** 60-second progressive disclosure, DRY single source of truth, `<= 250`-line briefs under `docs/context/` with 6 required sections, verified code anchors, and zero leaks.
4. **[Data Guidelines](../DATA_GUIDELINES.md):** `L0 → L3` bounded-resource engineering, sentinel/denominator/coverage/bitemporal geography quality, 3-leg trust & 2D `k >= 11` integrity/privacy isolation, and defensible exact-pinned search/insights.

---

## 2. Persistent Roster & Disjoint Ownership

Workers remain alive (`waiting` costs zero idle tokens) and are reused across waves. Authors edit in isolated `workspace:"share"` worktrees; read-only verifiers and the stall monitor use `workspace:"inherit"`.

### 7 Disjoint Domain Pods (100% Repo Coverage)

| Member | Workspace | Exclusive Ownership (Code + Context Brief) |
| --- | --- | --- |
| `expert-ingestion` | `share` | `read.py`, `sources/*` excl. `survey_*`, `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_contracts.py` → `docs/context/ingestion.md` |
| `expert-answers` | `share` | `answers.py`, `answers/checked_answers.csv`, `answers/sources.json`, `answers/limits.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json`, `expected_changes.json`, `scripts/run_check_tests.py`, `tests/test_answers.py`, `tests/test_answer_tables.py`, `tests/test_answer_rules.py`, `tests/test_row_rules.py` → `docs/context/answers.md` |
| `expert-silver-tools` | `share` | `tools/**` (`r2_silver_intake`, `voter_panel_partner_kit`, `nc_mail_arrival`, `survey_error_evidence`, `wait_time_poller`) → `docs/context/tools.md` |
| `expert-site` | `share` | `site/**` (React 19 + Vite 8 + Express 5 + static build + Playwright E2E + `site/scripts/` + `site/design/` + `site/public/`) → `docs/context/site.md` |
| `expert-quality-publish` | `share` | `publish.py`, `catalog.json`, `publishers.json`, `sources/survey_*`, `answers/assets/**`, `tests/test_publish.py`, `tests/test_survey_rules.py`, `tests/test_odd_survey_numbers.py`, `tests/test_corrections.py`, `tests/test_wrong_rows.py`, `tests/test_survey_oom_parity.py`, `tests/broken_rows.json` → `docs/context/quality-publish.md` |
| `expert-eavs-upstream` | `share` | Sibling `$HOME/Work/eavs_clc` upstream-PR audits/branches (never push unasked); coordinates `dad_data` migrations via `tk` tickets (`eavs-migration`, `eavs-upstream`) with owning pods → `docs/context/eavs-upstream.md` |
| `expert-devops-infra` | `share` | `.github/workflows/**`, `.github/actions/**`; live GitHub Actions (`gh`) failure triage/repair + cross-repo `/etl-workflow` resource, caching, and artifact-lifetime efficiency audits (routes non-`.github/**` pipeline fixes via `tk` `ci`/`refactor`) → `docs/context/devops-infra.md` |

### 9 Cross-Cutting, Verification & Ops Specialists

| Member | Workspace | Role & Exclusive Write Ownership |
| --- | --- | --- |
| `expert-juice` | `share` | Repo-wide read access; hunts unwired high-value surface gaps → `docs/context/juice.md` (`tk` tickets only) |
| `expert-steal` | `share` | Repo-wide read access; cross-pod bug-twin & pattern harvester → `docs/context/steal.md` (`tk` tickets only) |
| `expert-graph-explorer` | `share` | Read-only over public/Ring-0 `dad_data` data & code; uses `fast-search` / `fast-graph` (`ddk-pack graph`, `graph radar`, `explore macro\|cut\|bridge\|ablate`, `plane_g`, `InteractiveRadarSession`) to surface data/voting irregularities, data-quality defects, new relationships, and candidate insights → `docs/context/graph-explorer.md` + `tk` tickets tagged `graph-insights` (routes edits to owning pods) |
| `expert-harvester` | `share` | Read-only across `dad_data` tables & the 6-catalog public federation (`eavs-clc`, `refspec`, `spicyentities-v2`, `spicygov`, `congressional-tech`, `spicyregs`); uses DuckDB + `fast-search` to harvest unwired cross-table/warehouse joins, orphaned tables, underused RefSpec/v2 spines, schema/grain contradictions, and falsification-gated compound insights → `docs/context/warehouse-harvester.md` + deduplicated `tk` tickets routed to owning pods |
| `expert-archaeologist` | `share` | Worktree/branch inventory, safe pruning (`git branch -d` only), orphan salvage → `docs/context/archaeology.md` |
| `expert-triage` | `share` | Audit-first `dad-data-ticket-triage` runner across `.tickets/` → `docs/context/ticket-triage.md` |
| `verifier-code` | `inherit` | Read-only adversarial verifier for correctness, privacy/PII rules, 4-guide compliance, tests & scoring |
| `verifier-docs` | `share` | Context curator & `audit_context_briefs.py` gatekeeper; owns `docs/context/INDEX.md` & `docs/context/TRADEOFFS.md` and stewards root repo files (`README.md`, `LICENSE`, `LICENSES/`, `.gitignore`) |
| `monitor` | `inherit` | Loads `swarm_monitor`; wakes only if the swarm stalls |

**Shared-contract rules:**
- `site/src/normalize.ts` and `site/src/data/feeds.json` are owned by `expert-site` and consumed by `tools/wait_time_poller` (`expert-silver-tools`).
- `answers/assets/corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, and `state_files.csv` are owned by `expert-quality-publish` and copied into `site/dist/data/` during `site` builds.
- `site/src/data/table_corrections.csv` (1,140L) is owned by `expert-site` and distinct from `answers/assets/table_corrections.csv` (93L).
- `.github/workflows/**` and `.github/actions/**` are owned by `expert-devops-infra`; workflow path-filter or gate changes coordinate with owning pods and must never weaken CI checks to turn a failing workflow green.
- Never edit files outside your pod's ownership; route cross-pod work through clean-room `tk` tickets.

---

## 3. 4-Phase Wave Loop

1. **Sync & Orient:** Rebase/sync each `share` worktree onto current `main`, inspect commits since `Last verified commit:`, and refresh the pod brief's mental model.
2. **Ticket-First Fix, Refactor & Prune:**
   - Check `TICKETS_DIR=<primary-repo>/.tickets tk ls --status=open` for duplicates, create + `tk start <id>` before editing, and file secondary findings as `open` tickets.
   - Experts stay on Neon XHigh for discovery/design/corroboration and delegate scoped implementation to `Gemini Helium (XHigh)` subagents (`Workspace="inherit"` inside the `share` worktree).
   - Write a 5-point test plan, reproduce bugs in failing tests first, separate structural refactors from behavioral fixes, cap exploratory profiling at 10 minutes before locking a verified slice (deleting `.tmp/` spills), front-load recurring blind-review guards (path-separator normalization, `_` vs. `\b`, fail-closed unknown enum keys, balanced-paren checks, recursive JSON depth bounds), and delete dead code, unused helpers, and resolved backlog notes in the same slice.
   - Immediately after committing each slice, launch a non-blocking read-only `Gemini Neon (XHigh)` blind reviewer (`Workspace="inherit"`), corroborate every finding against live code/tests, fix confirmed issues, and hand off SHA(s) + ticket ID(s) + corroboration ledger to `@verifier-code` and `@verifier-docs`.
   - Leave sound code alone (`[saturated]`) instead of inventing cosmetic churn.
3. **Adversarial Verification & Context Audit:**
   - `@verifier-code` checks diffs, privacy/voter allowlists (`PRIVATE`, `pii_policy.py`, `ALLOWED_TELEMETRY_KEYS`), release/checksum fail-closed guards, anti-vacuity tests, and ownership boundaries.
   - `@verifier-docs` runs `audit_context_briefs.py` and checks anchor accuracy, line limits, zero leaks, and deduplication across `INDEX.md` and `TRADEOFFS.md`.
4. **Continuous Merge, Push, Close, Prune, Retro & Park:**
   - Coordinator lands cleared commits onto `main` continuously (preserving unrelated dirty files), closes resolved `tk` tickets with landed SHAs, syncs/rebases cleanly onto `origin/main` if needed, runs repo verification gates, automatically runs `git push origin main` (never force-push), prunes merged local/temporary helper branches (`git fetch --prune origin`, `git worktree prune`, `git branch -d`), writes a 5-bullet retro, posts `[done]` with no `@` mentions, and leaves healthy members `waiting` (or kills workers cleanly on explicit full wrap-up).

---

## 4. Competitive Scoring Rubric (Judged on User Value)

| Score | Criterion |
| --- | --- |
| **+3** | Real user-visible correctness, privacy/PII leak, release-integrity, or silent-data-corruption bug proven by a failing-before / passing-after test. |
| **+2** | High-leverage cohesive seam extraction from a large file, DRY consolidation, fail-closed hardening, dead-code/wrapper pruning, `eavs_clc` native-DDK migration slice, verified CI repair or measured CI/`/etl-workflow` resource/runtime savings, or verified data-quality/contradiction/relationship discovery backed by a reproducible witness query and FDR receipt (`graph-insights`). |
| **+1** | High-signal context brief improvement documenting a subtle invariant/tradeoff while pruning stale hotspots. |
| **−3** | YAGNI abstraction, missing ticket-first tracking, broken CI/audit/leak check, silenced/weakened CI gate or unmeasured efficiency claim, widened tolerance or weakened assertion, unverified claim or fraud accusation, p-hacked noise, PII/sub-`k=11` graph input, cross-pod ownership breach, or `eavs_clc`-only drift. |

---

## 5. Safety Boundaries

- **Always merge, push verified `main`, and prune; never deploy or push upstream PRs unasked:** Automatically run `git push origin main` (never force-push) and prune merged local branches/worktrees (`git branch -d`, `git worktree prune`) once coordinator gates pass on `main`. Never run `publish.py --publish`, `wrangler deploy`, or push external upstream PRs (`civictechdc/eavs_clc`) unless the user explicitly asks.
- **No PII or home-path leaks:** Enforce positive allowlists on voter/telemetry feeds and keep literal local home paths and tilde-home shortcuts out of tracked files.
- **Protect unrelated dirty work & branches:** Never reset/discard unrelated edits in the primary checkout and never run `git branch -D` on persistent swarm or foreign branches.
- **Respect R2 & catalog compatibility:** Keep `ddk-catalogs/eavs-clc/` live pointer compatibility until an explicit migration is authorized.
- **Never quote broadcast mentions:** Do not write literal `@all` or wake parked `@expert-*` workers in status recaps or helper briefs.
