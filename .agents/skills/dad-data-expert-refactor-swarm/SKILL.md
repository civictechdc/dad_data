---
name: dad-data-expert-refactor-swarm
description: >-
  Run, resume, audit, and maintain the persistent recurring `dad_data` Expert
  Refactor & Context `/swarm` (7 disjoint domain pods covering ingestion,
  answers, tools/silver intake, `site/`, quality/publish, `eavs_clc`
  upstream-parity & native-DDK migration, and DevOps/CI/`/etl-workflow`
  efficiency, plus 10 cross-cutting, verification, and ops specialists including
  `expert-graph-explorer`, `expert-harvester`, and `expert-r2-corpora`). Enforces `docs/CODE_STYLE.md`,
  `docs/TEST_PLANNING.md`, `docs/DOC_STANDARD.md`, `docs/DATA_GUIDELINES.md`,
  `docs/DESIGN_GUIDELINES.md`, `docs/context/` brief hygiene
  (`audit_context_briefs.py`), and zero personal-data or home-path leaks. Use
  when launching or waking a recurring `dad_data` refactor wave, fixing or
  optimizing CI/ETL workflows, auditing `docs/context/` briefs, planning
  `eavs_clc` native-DDK migrations, or coordinating multi-pod verification. Not
  for single-pod edits outside a wave, standalone ticket triage (use
  `dad-data-ticket-triage`), or cross-site dashboard/UX Council reviews (use
  `civic-data-design-council`).
---

# `dad_data` Expert Refactor & Context Swarm

Coordinate the persistent, recurring **17-worker `dad_data` Expert Refactor & Context `/swarm`**. This skill **composes**—never duplicates—the repository's single-source-of-truth guides and charter:

- **[`docs/CODE_STYLE.md`](../../../docs/CODE_STYLE.md)** — XP simple design, 80/20 DI (no monkey-patching internals; data-driven contracts over duplicated domain lists/ceilings), fail-closed privacy allowlists, god-file ratchets, and zero leaks.
- **[`docs/TEST_PLANNING.md`](../../../docs/TEST_PLANNING.md)** — Test-first 5-point plans, planted negative controls, DI-clean local tests, exact CI parity commands, and honest unverified-scope reporting.
- **[`docs/DOC_STANDARD.md`](../../../docs/DOC_STANDARD.md)** — 60-second progressive disclosure, DRY single source of truth, `<= 250`-line briefs under `docs/context/` with 6 required headings, verified anchors, and zero leaks.
- **[`docs/DATA_GUIDELINES.md`](../../../docs/DATA_GUIDELINES.md)** — `L0 → L3` bounded-resource pipelines, sentinel/denominator/coverage/bitemporal geography rules, 3-leg trust & 2D `k >= 11` privacy isolation, and defensible insights.
- **[`docs/DESIGN_GUIDELINES.md`](../../../docs/DESIGN_GUIDELINES.md)** — Anti-sprawl IA, plain-English voice & 3-Rule honesty, `Paper / Ink / Blue / Orange` visual restraint, WCAG 2.1 AA, and `320px`/`390px` mobile ergonomics.
- **[`docs/context/SWARM_MISSION.md`](../../../docs/context/SWARM_MISSION.md)** — Canonical 16-worker roster, disjoint ownership, 4-phase wave loop, scoring rubric, and safety boundaries.
- **[`docs/context/INDEX.md`](../../../docs/context/INDEX.md)** & **[`docs/context/TRADEOFFS.md`](../../../docs/context/TRADEOFFS.md)** — Routing table and cross-pod tradeoffs.

---

## 1. Mode Selection

| User intent | Mode | Action |
| --- | --- | --- |
| Start or wake a wave | **Wave Run** (§2) | Check `swarm{action:"status"}`, reuse sleeping members (or spawn missing roster members from `SWARM_MISSION.md`), run the 4-phase loop, merge cleared slices continuously, rebase/verify/push `main`, prune merged branches/worktrees, retro, and park (`waiting`). |
| Fix broken CI or audit ETL/CI efficiency | **DevOps & ETL Gate** (§7) | Wake `@expert-devops-infra` (loads `etl-workflow`), inspect live GitHub Actions (`gh run list` / `--log-failed`), repair `.github/**` workflows or route root-cause bugs via `tk`, and eliminate measured CI/ETL waste. |
| Check/repair context briefs | **Context Audit** (§3) | Run `scripts/audit_context_briefs.py`; wake `@verifier-docs` or the owning `@expert-*` only for reported violations (no automatic push outside a Wave Run). |
| Drive `eavs_clc` parity/migration | **Upstream Parity** (§4) | Run `expert-eavs-upstream` against `$HOME/Work/eavs_clc` and route `dad_data` migration slices via `tk` (`eavs-migration`, `eavs-upstream`). |
| Verify `site/` changes | **Site Gate** (§5) | Run `site/` typecheck, unit/live tests, Express + Playwright E2E, and static-build smoke checks per `TEST_PLANNING.md` §6. |
| Explore graph irregularities/insights | **Graph Exploration** (§6) | Wake `expert-graph-explorer` with pure-CPU `fast-search` / `fast-graph` over public/Ring-0 outputs; file `graph-insights` `tk` tickets. |
| Harvest cross-table / warehouse joins | **Warehouse Harvesting** (§8) | Wake `expert-harvester` to scan `dad_data`, the 6-catalog federation, and sibling `spicy-docs` via DuckDB + `fast-search`; file deduplicated `tk` tickets. |
| Survey/clean R2 buckets & local corpora | **R2 & Corpora Curation** (§9) | Wake `expert-r2-corpora` to inventory all live R2 buckets + `$HOME/Work/corpora` (incl. `non-spicyregs`), file unintegrated-data tickets, archive unique non-PII civic raw files to `dad-spicygov-raw`, and prune verified duplicate/dead data with ledger receipts. |
| Audit dashboards, UX, or cross-site data products | **Council Review** | Invoke the global `civic-data-design-council` skill (via host skill discovery) to run the 7-member Data + Design/IA Council and route deduplicated tickets back into the swarm. |
| Single-pod task outside a wave | **Fast Onboarding** | Read `INDEX.md`, `TRADEOFFS.md`, and the matching `docs/context/<area>.md` brief; do **not** start a `/swarm`. |

---

## 2. Wave Execution & Continuous Merge Protocol

Follow the canonical 17-worker ownership map, 4-phase loop, and scoring rubric in [`docs/context/SWARM_MISSION.md`](../../../docs/context/SWARM_MISSION.md). Operational rules for the coordinator:

1. **Reuse sleeping workers & enforce collision fences:** Never `kill` healthy experts between waves. On resume, verify each sleeping `share` worker's worktree still exists on disk (if external cleanup removed it, `fork` the worker onto a fresh `share` worktree at current `HEAD` before killing the broken-workspace predecessor), wake `@monitor` if `stopped`, and publish current `HEAD` short SHA (`git rev-parse --short HEAD`) plus an explicit **Collision Fence** listing any files/branches owned by active foreign worktrees (`git worktree list`). Mount long-running external coding worktrees under persistent `$HOME/Work/.wt/` (never `/private/tmp/`, which reboots wipe) and pace parallel external coding lanes (`<= 3` concurrent) to avoid host swap storms. Switch models only via `swarm{action:"model"}`—never `kill` and re-`add`.
2. **Never broadcast unnecessarily:** Never write literal `@all` or mention parked `@expert-*` workers in recaps or helper briefs (use backticked names like `` `expert-site` ``).
3. **Subagent & reviewer workflow:** Experts stay on `Gemini Neon (High/XHigh)` for discovery/design/corroboration, delegate scoped edits strictly to `Gemini Helium (XHigh)` or `Gemini Neon` (`Workspace="inherit"`, zero Codex/Astra/Sol and zero Opus/Fable), and run a non-blocking policy-read-only `Gemini Neon (High/XHigh)` blind reviewer before handing off to `@verifier-code` and `@verifier-docs`. Blind reviewers explicitly verify: Rule 1 filed counts vs. Rule 3 derived-rate masking (`1c27999` `fits_mart_4` parity), live-upstream `answers/assets/table_corrections.csv` vs. published-snapshot `site/src/data/table_corrections.csv` split (`55859c0`), double-pass HTML sanitization (`stripTags -> decodeEntities -> stripTags`, `08b24df`), `lstat`+`is_relative_to` contained directory walks with host-path-free errors (`6d56eb6`), `R2_BUCKET_NAME=dad-spicygov` on `publish.py` rehearsals (`0` `s3://rehearsal` leaks in `out/release/`, `origin/main` refetched when contract copy touches `answers.recipe()`, and `urn:ddk:publisher:discovery` budget below the 512 KiB D1 cap), public Ring-0 ODCS auditing (`audit_silver_outputs.py`) alongside zero-PII checks before any `silver_private/v1/` -> `silver/v1/` promotion, exact-pin `R - (|S| - 1) > k` slack parity (rejecting `(k, 1, ..., 1)` pins like `rem == 12, n_sup == 2` and unifying monotonic nested sums `top <= all` at `<= k + 1` across county & CD rollups; `2db513a2`, `9e5fe8c3`, `0096a41b`, `dd-u6rp`), pure Arrow Parquet serialization for nested `pa.list_` schemas (`intake/writers.py:_dataframe_to_arrow_table` avoiding `pd.ArrowDtype(pa.list_)` `pd.read_parquet()` crashes; `e824b2d7`), and `tests/test_row_rules.py` + `tests/test_wrong_rows.py` lockstep on `tests/broken_rows.json` whenever an ODCS contract quality rule or 3-valued SQL Boolean changes (`4ca52c95`, `717a7f76`).
4. **Coordinator merge gates (run on landed/rebased `main` before EVERY push — including after dead-code deletions or symbol moves that can break `docs/context/` anchors, per `6d56eb6 -> 63155a6` CI `52449331643`):**
   - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
   - `uv run ruff check . && uv run ruff format --check .` (or scoped to touched Python subpackages)
   - Targeted `pytest` suites + `uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json` when contracts/sources/answers change
   - `site/` or `tools/` CI-parity checks from [`docs/TEST_PLANNING.md#6-exact-verification-commands-ci-parity`](../../../docs/TEST_PLANNING.md#6-exact-verification-commands-ci-parity) matching the touched surface
5. **Merge, push, failure recovery & hygiene (Wave Runs):**
   - Close resolved `tk` tickets (`TICKETS_DIR=<primary-repo>/.tickets`) immediately upon cherry-picking onto `main`.
   - If a cherry-pick conflicts, run `git cherry-pick --abort` and return the slice to its owning pod. If a post-merge coordinator gate fails, revert/reset the unpushed slice before pushing.
   - Inside an authorized Wave Run (or when the user explicitly authorizes pushing), run `git fetch --prune origin`, rebase onto `origin/main` (re-running affected gates if remote advanced or a push rejects non-fast-forward), run `git push origin main` (never force-push), prune merged local/temporary branches (`git branch -d`, never `-D`) and `git worktree prune`, write a 5-bullet retro, and post `[done]` with zero `@` mentions.
   - Never run `publish.py --publish`, `wrangler deploy`, or push external upstream PRs (`civictechdc/eavs_clc`) without explicit user approval.

---

## 3. Context-Brief Auditor (`audit_context_briefs.py`)

```bash
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"
python3 -S -B -m unittest discover -s .agents/skills/dad-data-expert-refactor-swarm/scripts -p 'test_*.py' -v
```

Exits `0` (pass), `1` (violations), or `2` (usage error / missing root). Enforces root doc limits (`AGENTS.md <= 200`L, `CLAUDE.md <= 60`L), all 5 pinned guides (`<= 220`L, pinned in `CLAUDE.md` and linked in `AGENTS.md`), context docs (`INDEX.md <= 80`L, `SWARM_MISSION.md <= 180`L, `TRADEOFFS.md <= 250`L), all 7 required domain briefs + specialist briefs (`<= 250`L, indexed in `INDEX.md`, `Last verified commit:` SHA, exact 6 `##` headings with no extras, `## Mental Model` `1..15` non-empty lines), fence-aware Markdown links/anchors, file/line/symbol anchors, and zero local home-path or tilde-home leaks.

---

## 4. `eavs_clc` Upstream-Parity & Native-DDK Migration Protocol

Owned by `expert-eavs-upstream` (`docs/context/eavs-upstream.md`, sibling `$HOME/Work/eavs_clc`):

1. **Active fork integration branch, zero `dad_data`-only drift:** Treat `mikewolfd/eavs_clc` `main` as the active integration branch where clean, minimal upstream-targeted PRs merge to stay current while `civictechdc/eavs_clc` PRs await review; never push to upstream `civictechdc/eavs_clc` without explicit user approval.
2. **Keep `dad_data` unpinned & track live status in `docs/context/eavs-upstream.md`:** Never re-introduce an `eavs` dependency in `pyproject.toml`; read `docs/context/eavs-upstream.md` for live remaining legacy touchpoints (`seeufdd-dz38`, `dd-7dp2`) and route slices via `tk` (`eavs-migration`, `eavs-upstream`).
3. **Preserve live R2/catalog compatibility:** Never rename live bucket keys (`ddk-catalogs/eavs-clc/...`) without an explicit migration plan and user approval.

---

## 5. `site/` Verification Protocol

Owned by `expert-site` (`docs/context/site.md`). Run the exact Express + Playwright E2E + static parity commands (with `EXIT`-trapped server PIDs) documented in [`docs/TEST_PLANNING.md#dad-site-site-siteyml`](../../../docs/TEST_PLANNING.md#dad-site-site-siteyml).

---

## 6. `fast-graph` Exploration Protocol

Owned by `expert-graph-explorer` (`docs/context/graph-explorer.md`; policy read-only; pure-CPU `fast-search` from `$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`):

1. **Verified surface:** Use `fast-search ddk-pack graph`, `attach-graph`, `graph {pack-atlas,radar,macro,sparql,cte,four-cycle}`, `explore {macro,cut,bridge,ablate}`, `plane_g.scout_missing_links`, `graph_density`, and `InteractiveRadarSession` (check `--help` before scripting flags).
2. **Isolation & FDR discipline:** Store binary packs strictly in `$HOME/.cache/dad-data-graph-explorer/` (never commit packs). Scan ONLY public, aggregate, or Ring-0 non-PII tables—never Ring-1 PII or sub-`k=11` cells. Track adaptive exploration budgets with `InteractiveRadarSession` and label unverified findings `"Unusual, not proven wrong"` until primary filings confirm `basis=contradiction` vs. `basis=judgment`.
3. **Handoff:** Deduplicate against `answers/assets/{doubtful_numbers,corrections}.csv` and `.tickets/`, then file `graph-insights` tickets with reproducible SQL/Parquet witness queries.

---

## 7. DevOps, CI & `/etl-workflow` Efficiency Protocol

Owned by `expert-devops-infra` (`docs/context/devops-infra.md`; load the `etl-workflow` skill via host skill discovery before auditing workflow/pipeline efficiency):

1. **Fix broken CI first:** Check live runs (`gh run list --repo civictechdc/dad_data --limit 15`, `gh run view <id> --log-failed`) at wave start. Repair `.github/**` defects directly and route root-cause code/SQL failures to owning pods via `tk`. Never weaken or skip tests/gates to turn CI green.
2. **Optimize measured CI & ETL waste:** Enforce PR-only `concurrency`, content-hash caching, scoped path filters preserving cross-pod triggers, `timeout-minutes`, artifact read-after-write polling, and full test parity. Keep edits inside `.github/**` + `docs/context/devops-infra.md`; route measured non-`.github/**` pipeline optimizations via `tk` (`ci`, `refactor`).

---

## 8. Cross-Table, Multi-Warehouse & `spicy-docs` Harvesting Protocol

Owned by `expert-harvester` (`docs/context/warehouse-harvester.md`; policy read-only; compose `civic-election-data-architect` and `kg-search-topology` via host skill discovery):

1. **Harvest unwired joins, orphans, dark supply & spines:** Audit `dad_data` (`catalog.json`, `wording.json`, `answers/tables/*.sql`), the live 6-catalog federation (`federation.json`, `record-graph.json`, `ontology-index.json`), and upstream `$HOME/Work/spicy-stack/spicy-docs` (`src/spicy_docs/sources/`, `spicy_docs_citations`, `spicy_docs_persons`, `leaf_anchors.py`) using DuckDB + `fast-search`. Derive source counts dynamically at runtime rather than hardcoding them.
2. **Respect all data & design guardrails:** Enforce `DATA_GUIDELINES.md` (privacy/enclave walls, `spicyentities-v2` over deprecated v1, `strict`/`balanced` prose-allowlisted citations, closed-roster-only `spicy_docs_persons`, conduit blocking, competing explanations + placebo controls) and `DESIGN_GUIDELINES.md` (fold into existing surfaces before proposing standalone pages; zero composite "corruption/friction" scores).
3. **Route via deduplicated `tk` tickets:** Check existing open tickets first, keep edits inside `docs/context/warehouse-harvester.md`, and route actionable code/schema/UI work to owning pods with reproducible witness queries.

---

## 9. R2 Buckets & Local Corpora Curation Protocol

Owned by `expert-r2-corpora` (`docs/context/r2-corpora.md`):

1. **Survey & diagnose unintegrated data:** Inventory all live Cloudflare R2 buckets (using `load_r2_token` + `R2Client` from `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py`) alongside `$HOME/Work/corpora/` (incl. `non-spicyregs/`) and civic raw mirrors under `$HOME/Work/`. Cross-check against `dad_data`, live catalogs, `eavs_clc`, and sibling repos; file deduplicated `r2-corpora` `tk` tickets diagnosing why each valuable dataset is not yet wired.
2. **Fail-closed archival & cleanup guardrails:** Enforce the **Cross-Repo Local-Delete Freeze** (ZERO local deletes under `$HOME/Work/artifacts/` or `$HOME/Work/corpora/` outside `dad_data`-exclusive paths without cross-repo grep + sibling repo-owner allowlist + explicit user sign-off). Never touch `ddk-catalogs/*/current.json`, pinned release objects, Ring-1 PII (`private_voter_panel/`, `.pepper.env`), `IN-USE-DO-NOT-DELETE.txt` holds, `non-spicyregs/README.txt` preserved trees/symlinks, or active sibling builds. Never dedup identical SHA-256 objects across distinct county, election-date, or party tokens (treat as upstream mislabeling collisions). Upload unique non-PII civic raw files only to private `dad-spicygov-raw` (`assert_no_private_leaks` + MD5/size HEAD verify), require public Ring-0 ODCS audit (`audit_silver_outputs.py`) alongside zero-PII checks before promoting `silver_private/v1/` -> `silver/v1/`, prove identical SHA-256 against a live survivor plus zero manifest/lineage/repo refs before any R2 delete, and log every action to `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl`.
