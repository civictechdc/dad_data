---
name: dad-data-expert-refactor-swarm
description: >-
  Run, resume, audit, and maintain the persistent recurring `dad_data` Expert
  Refactor & Context `/swarm` (7 disjoint domain pods covering ingestion,
  answers, tools/silver intake, `site/`, quality/publish, `eavs_clc`
  upstream-parity & native-DDK migration, and DevOps/CI/`/etl-workflow`
  efficiency, plus 9 cross-cutting, verification, and ops specialists including
  `expert-graph-explorer` powered by `fast-search` / `fast-graph` and
  `expert-harvester` for cross-table & multi-warehouse join/insight harvesting). Enforces
  `docs/CODE_STYLE.md`, `docs/TEST_PLANNING.md`, `docs/DOC_STANDARD.md`,
  `docs/DATA_GUIDELINES.md`, `docs/context/` brief hygiene
  (`audit_context_briefs.py`), and zero personal-data or home-path leaks. Use
  when launching or waking a recurring `dad_data` refactor wave, fixing or
  optimizing CI workflows and ETL efficiency, auditing `docs/context/` briefs,
  planning `eavs_clc` upstream-parity/native-DDK migrations, or coordinating
  `site/` verification across pods. Not for ad-hoc 1-2 line edits or standalone
  ticket triage without a swarm (use `dad-data-ticket-triage`).
---

# `dad_data` Expert Refactor & Context Swarm

Coordinate the persistent, recurring **16-worker `dad_data` Expert Refactor & Context `/swarm`** so long-lived domain experts build mastery over fixed territories, land high-value bug fixes and evolutionary refactors, keep CI fast and green with `/etl-workflow` efficiency rigor, keep `dad_data` decoupled from custom `eavs_clc` fork drift, and maintain crisp `docs/context/` briefs that onboard fresh contributors or agents in under 60 seconds.

This skill **composes**—never duplicates—the repository's single-source-of-truth guides:

- **[`docs/CODE_STYLE.md`](../../../docs/CODE_STYLE.md)** — XP simple design, fail-closed contracts, privacy/PII allowlists, evolutionary refactoring & god-file seam extraction, DX, and zero leaks.
- **[`docs/TEST_PLANNING.md`](../../../docs/TEST_PLANNING.md)** — Test-first 5-point plans, planted negative controls, pure Python/Node/Vitest checks, DocSpec checks, and honest unverified-scope reporting.
- **[`docs/DOC_STANDARD.md`](../../../docs/DOC_STANDARD.md)** — 60-second progressive disclosure, DRY single source of truth, `<= 250`-line shared actor briefs with 6 required sections, verified anchors, and zero leaks.
- **[`docs/DATA_GUIDELINES.md`](../../../docs/DATA_GUIDELINES.md)** — `L0 → L3` data engineering spine, sentinel/denominator/coverage/bitemporal geography quality, 3-leg trust & 2D `k >= 11` integrity/privacy isolation, and defensible search/insights standards.
- **[`docs/context/SWARM_MISSION.md`](../../../docs/context/SWARM_MISSION.md)** — 16-worker roster, disjoint ownership boundaries, wave loop, scoring rubric, and safety boundaries.
- **[`docs/context/INDEX.md`](../../../docs/context/INDEX.md)** & **[`docs/context/TRADEOFFS.md`](../../../docs/context/TRADEOFFS.md)** — Routing table and cross-pod architectural tradeoffs.

---

## 1. Mode Selection

| User intent | Mode | Action |
| --- | --- | --- |
| Start or wake a wave | **Wave Run** (§2) | Inspect `swarm{action:"status"}`, reuse sleeping members (or spawn the 16-worker roster if absent), run the 4-phase loop, merge cleared slices continuously, rebase/verify/push `main`, prune merged branches/worktrees, retro, and park (`waiting`). |
| Fix broken CI or audit ETL/CI efficiency | **DevOps & ETL Gate** (§8) | Wake `@expert-devops-infra` (loads `etl-workflow`), inspect live GitHub Actions (`gh run list` / `--log-failed`), repair broken `.github/**` workflows or route root-cause code bugs via `tk`, and eliminate measured CI/ETL waste. |
| Check/repair context briefs | **Context Audit** (§4) | Run `scripts/audit_context_briefs.py`; wake `@verifier-docs` or the owning `@expert-*` only for reported violations. |
| Drive `eavs_clc` parity/migration | **Upstream Parity** (§5) | Run the `expert-eavs-upstream` audit against `$HOME/Work/eavs_clc` and route `dad_data` migration slices via `tk` tickets (`eavs-migration`, `eavs-upstream`). |
| Verify `site/` changes | **Site Gate** (§6) | Run `site/` typecheck, unit/live tests, Express + Playwright E2E, and static-build smoke checks. |
| Explore graph irregularities/insights | **Graph Exploration** (§7) | Wake `expert-graph-explorer` with `fast-search` / `fast-graph` over public/Ring-0 outputs; file `graph-insights` `tk` tickets routed to owning pods. |
| Harvest cross-table / warehouse joins | **Warehouse Harvesting** (§9) | Wake `expert-harvester` to scan `dad_data` tables, the 6-catalog public federation (`refspec`, `spicyentities-v2`, `spicygov`, `congressional-tech`, `spicyregs`), and `spicy-docs` (`sources/` + `citations` + `persons`) via DuckDB + `fast-search`; file deduplicated spine/insight `tk` tickets. |
| Single-pod task outside a wave | **Fast Onboarding** | Read `INDEX.md`, `TRADEOFFS.md`, and the matching `docs/context/<area>.md` brief; do **not** start a `/swarm`. |

---

## 2. 16-Worker Roster & Wave Lifecycle (Reuse; Never Kill Healthy Experts)

Always check `swarm{action:"status"}` first. Keep the exact disjoint map from [`docs/context/SWARM_MISSION.md`](../../../docs/context/SWARM_MISSION.md#2-persistent-roster--disjoint-ownership):

- **7 Domain Pods (`workspace:"share"`):** `expert-ingestion` (`ingestion.md`), `expert-answers` (`answers.md`), `expert-silver-tools` (`tools.md`), `expert-site` (`site.md`), `expert-quality-publish` (`quality-publish.md`), `expert-eavs-upstream` (`eavs-upstream.md`), `expert-devops-infra` (`devops-infra.md`, owns `.github/**` CI workflows/actions + `/etl-workflow` efficiency audits).
- **9 Cross-Cutting / Verification / Ops Workers:** `expert-juice` (`juice.md`, `share`), `expert-steal` (`steal.md`, `share`), `expert-graph-explorer` (`graph-explorer.md`, `share`, read-only `fast-search` / `fast-graph` explorer filing `graph-insights` `tk` tickets), `expert-harvester` (`warehouse-harvester.md`, `share`, read-only cross-table & 6-catalog federated warehouse join/spine/insight harvester filing deduplicated `tk` tickets), `expert-archaeologist` (`archaeology.md`, `share`), `expert-triage` (`ticket-triage.md`, `share`, runs `dad-data-ticket-triage`), `verifier-code` (`inherit`, read-only adversarial code/privacy/3-rule verifier), `verifier-docs` (`share`, owns `INDEX.md` & `TRADEOFFS.md` and gates `audit_context_briefs.py`), `monitor` (`inherit`, loads `swarm_monitor`).

Wave rules:

1. **Reuse sleeping workers:** Never `kill` healthy experts between waves. On resume, wake `@monitor` if `stopped`, then wake active pods with current `HEAD` short SHA (`git rev-parse --short HEAD`) to rebase/sync their `share` worktree onto `main` before starting.
2. **Quota/model continuity:** Switch models only via `swarm{action:"model"}` when hitting quota or requested by the user—never `kill` and re-`add`.
3. **Never broadcast unnecessarily:** Do not write literal `@all` or mention parked `@expert-*` workers in status recaps or helper briefs (use backticked names like `` `expert-site` ``).
4. **Ticket-first -> Helium XHigh fixer -> Neon XHigh async blind review:**
   - Point `tk` at the primary repo's `.tickets/` via `TICKETS_DIR=<primary-repo>/.tickets` so worktrees share one ledger. Check for duplicates, create + `tk start <id>` before editing, and keep secondary discoveries as `open` tickets.
   - Experts stay on Neon XHigh for discovery, design, ticket scoping, and finding corroboration; delegate scoped implementation edits to `Gemini Helium (XHigh)` subagents (`Workspace="inherit"` inside the expert's `share` worktree).
   - Front-load recurring review checks in fixer briefs: fail-closed PII/voter allowlists (`PRIVATE`, `pii_policy.py`, `ALLOWED_TELEMETRY_KEYS`), recursive JSON depth bounds, path-separator normalization (`\` → `/`), underscore-delimited IDs vs. `\b`, fail-closed unknown enum/measure keys, balanced-paren SQL/regex checks, XML entity bans (`XML_FORBIDDEN`), atomic staging/checksum guards, `finished.json` + `expected_changes.json` release integrity, zero `eavs_clc`-only drift, and a 10-minute cap on exploratory profiling (cleaning up `.tmp/` spills immediately).
   - After committing each slice, fire a non-blocking read-only `Gemini Neon (XHigh)` blind reviewer (`Workspace="inherit"`), continue brief/next-ticket work, then corroborate every finding against live code/tests before handing off committed SHA(s), ticket ID(s), and corroboration ledger to `@verifier-code` and `@verifier-docs`.
5. **Disjoint ownership & shared contracts:** Never touch another pod's files. Cross-pod changes (`site/src/normalize.ts` & `site/src/data/feeds.json` read by `tools/wait_time_poller`; `answers/assets/*` consumed by `site/` build; `eavs` imports in `functions/`) coordinate via `tk` tickets and the owning pod.

---

## 3. Continuous Commit, Merge, Push, Prune, Retro & Park Protocol

1. **Merge & sync cleared slices continuously:** Preserve unrelated dirty files in the primary checkout. Cherry-pick/merge approved commits onto `main` as `@verifier-code` and `@verifier-docs` clear them (land shared-contract or guard fixes first, `verifier-docs` last so `INDEX.md` / `TRADEOFFS.md` reflect the wave). Stamp `Last verified commit:` with a `main`-reachable ancestor SHA. Before pushing, run `git fetch --prune origin` and cleanly rebase local `main` onto `origin/main` if remote advanced.
2. **Close tickets on landing:** Immediately run `tk add-note <id> "Landed on main (<sha>); verified: ..." && tk close <id>`.
3. **Run coordinator gates on landed/rebased tree:**
   - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py`
   - `.venv/bin/ruff check . && .venv/bin/ruff format --check .` (or scoped to touched Python subpackages)
   - Targeted `pytest` suites + `ddk check project.ddk.json && ddk check answers.ddk.json` when contracts/sources/answers change
   - `site/` gate (§6) when `site/**` or `answers/assets/**` change
   - Tool-specific checks (`tools.yml` parity) when `tools/**`, `site/src/normalize.ts`, or `site/src/data/feeds.json` change
4. **Always push verified `main` and prune hygiene:** Once coordinator gates pass on the rebased `main`, automatically run `git push origin main` (never force-push). Delete dead code, orphaned helpers, stale ratchet entries, temporary wave scratch/spill directories (such as `.tmp/`), and resolved `Refactor Backlog` items. Run `git fetch --prune origin`, `git worktree prune`, and `git branch -d` on merged local/temporary helper branches (never `-D`, never active persistent swarm branches, never foreign branches).
5. **5-bullet Wave Retro before parking:** Synthesize highest-ROI catches, top friction, recurring blind-review failure classes, 1–2 concrete upgrades to codify in `SWARM_MISSION.md`, and diminishing-returns verdict.
6. **Never deploy or push upstream PRs unasked:** Never run `publish.py --publish`, `wrangler deploy`, force-push, or push external upstream PRs (`civictechdc/eavs_clc`) without explicit user request. Leave healthy members `waiting` between waves (or `kill` all workers and prune worktrees on explicit full wrap-up), and post `[done] Wave N landed & pushed (<summary>)` with zero `@` mentions.

---

## 4. Context-Brief Auditor (`audit_context_briefs.py`)

Run before landing or whenever checking `docs/context/` health:

```bash
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --json
```

Exits `0` on pass, `1` on violations, `2` on usage error / missing `--repo-root`. Enforces line budgets (`CODE_STYLE.md`, `TEST_PLANNING.md`, `DOC_STANDARD.md`, `DATA_GUIDELINES.md` `<= 220`L; `INDEX.md` `<= 80`L; `TRADEOFFS.md` `<= 250`L; `SWARM_MISSION.md` `<= 180`L; every `docs/context/<area>.md` `<= 250`L), `Last verified commit:` header, all 6 required `##` headings, `## Mental Model` `<= 15` non-empty lines, repo-internal Markdown link + heading resolution, backticked `file:symbol` / line-range verification (skipping external `$HOME/` and `eavs_clc/` refs), and zero local home-path or tilde-home leaks.

---

## 5. `eavs_clc` Upstream-Parity & Native-DDK Migration Protocol

Owned by `expert-eavs-upstream` (brief: `docs/context/eavs-upstream.md`, sibling repo: `$HOME/Work/eavs_clc`):

1. **Zero `dad_data`-only drift in `eavs_clc`:** Any change retained in `eavs_clc` must be scoped cleanly as an upstream PR candidate for `civictechdc/eavs_clc` (matching `3a441c4` / `7150dac`: upstream + open PRs `#39, #40, #41, #42, #44, #45`, commit `71a677a`; `767e2d6`'s USDA fixes were reverted by `3a441c4`).
2. **Drive native-DDK migration via `tk`:** Track every remaining dependency on the pinned `mikewolfd/eavs_clc@b670ddbd07` fork commit (`functions/notice_reason_shares/run.py`, `functions/state_survey_ratios/run.py`, `functions/precinct_towns/rules.py` — noting `eavs.io` was already deleted in `3a441c4` — `functions/eric_membership/run.py`, carried-over catalog survey tables, `moved_rows.csv` reference, `wait_times_ingest.py`, and safe `urn:eavs-clc:*` decoupling) as tickets tagged `eavs-migration` / `eavs-upstream`.
3. **Preserve live R2/catalog compatibility:** Never rename live bucket keys (`ddk-catalogs/eavs-clc/...`) without a coordinated migration plan and explicit user approval.

---

## 6. `site/` Verification Protocol

Owned by `expert-site` (brief: `docs/context/site.md`, matching `.github/workflows/site.yml`):

```bash
cd site
npm run typecheck && npm test
npm run build && npm start &   # then: npm run test:e2e
SITE_URL=https://vote.civictechdc.org npm run build:static && npm run test:static
```

For full parity with CI, also run `npm run serve:static` + `npm run test:e2e:static` + `npm run test:smoke:static` (Playwright module required via `PLAYWRIGHT_MODULE_PATH`).

---

## 7. `fast-graph` Exploration Protocol

Owned by `expert-graph-explorer` (brief: `docs/context/graph-explorer.md`, pure CPU NumPy/stdlib `fast-search` from `$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`):

1. **Verified CLI & Python surface:** Pack and inspect public/Ring-0 outputs using `fast-search ddk-pack graph`, `fast-search attach-graph`, `fast-search graph pack-atlas`, `fast-search graph radar`, `fast-search explore macro` / `fast-search graph macro`, `fast-search explore cut`, `fast-search explore bridge`, `fast-search explore ablate`, `fast-search graph sparql`, `fast-search graph cte`, and `fast-search graph four-cycle`, plus `fast_search.plane_g.scout_missing_links`, `fast_search.graph_density.{scan_directory_churn, detect_temporal_bursts, rank_disguised_dense_cores, localize_hodge_cyclic_knots}`, and `fast_search.graph_session.InteractiveRadarSession` (`DonationOnlineEBHState`, `DonationELONDState`). Check `--help` on each subcommand before scripting flags.
2. **Cache & isolation boundaries:** Store `csr-v2`, `FSGA0001`, `FSMA0001`, and `FSGX0001` packs strictly in `$HOME/.cache/dad-data-graph-explorer/` (never commit binary packs to `dad_data`). Build packs ONLY over public, aggregate, or Ring-0 non-PII tables (`answers/`, public `sources/`, Ring-0 Silver aggregates) — never Ring-1 voter-level PII or sub-`k=11` cells.
3. **Epistemic & FDR discipline:** Label every finding `"Unusual, not proven wrong"` until primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`. Track adaptive exploration budgets via `InteractiveRadarSession` (online e-BH / e-LOND) to prevent p-hacking noisy election cells.
4. **Owning-pod handoff:** Cross-check `answers/assets/doubtful_numbers.csv` and `answers/assets/corrections.csv` for duplicates, then file `tk` tickets tagged `graph-insights` with a reproducible SQL/Parquet witness query (e.g., from `export_audit_queries`) routed to `expert-answers`, `expert-site`, or `expert-quality-publish`.

---

## 8. DevOps, CI & `/etl-workflow` Efficiency Protocol

Owned by `expert-devops-infra` (brief: `docs/context/devops-infra.md`; MUST load the `etl-workflow` skill at `$HOME/.gemini/config/skills/etl-workflow/SKILL.md` before designing or auditing workflow/pipeline efficiency changes):

1. **Fix broken CI first:** Check live GitHub Actions runs (`gh run list --repo civictechdc/dad_data --limit 15`, `gh run view <id> --log-failed`) at the start of every wave. Repair `.github/workflows/**` and `.github/actions/**` defects directly (ticket-first -> Helium XHigh fixer -> Neon XHigh blind review) and route root-cause code/SQL failures to the owning pod via `tk` with exact failing job logs and repro commands. Never weaken, skip, or delete tests/gates to turn CI green.
2. **Optimize CI cost, speed, and parity:** Eliminate redundant CI work via PR `concurrency` cancel-in-progress, content-hash-bound caching (`astral-sh/setup-uv`, Playwright/Chromium, DuckDB CLI, `docspec-rs`), scoped path filters preserving cross-pod triggers (`tools.yml` <-> `site/src/normalize.ts` & `feeds.json`; `site.yml` <-> `answers/assets/**`; `survey.yml` <-> transitive `sources/`), explicit `timeout-minutes`, artifact read-after-write polling, and full test parity (no silent skips of `docspec` tests in `check.yml`).
3. **Cross-repo `/etl-workflow` efficiency sweeps:** When CI is green, trace end-to-end data movement, artifact lifetimes, repeated scans/hashes/decodes, memory/spill bounds, and incremental reuse across `read.py`, `answers.py`, `publish.py`, `sources/`, `tools/**`, and `site/**`. Measure the mechanism before claiming waste, keep edits strictly inside `.github/**` + `docs/context/devops-infra.md`, and route measured non-`.github/**` pipeline optimizations to owning pods via `tk` tickets (`ci`, `refactor`).

---

## 9. Cross-Table & Multi-Warehouse Harvesting Protocol

Owned by `expert-harvester` (brief: `docs/context/warehouse-harvester.md`; applies `/civic-election-data-architect`, `/kg-search-topology`, `/mad-scientist`, and `$HOME/Work/fast-silicon/packages/fast-search/GRAPH_INSIGHTS_GUIDE.md`):

1. **Harvest unwired joins, orphans, dark supply & reference spines:** Audit `dad_data` (`catalog.json`, `wording.json`, `answers/tables/*.sql`), the live 6-catalog federation (`federation.json`, `record-graph.json`, `ontology-index.json`), and upstream `$HOME/Work/spicy-stack/spicy-docs` (`100` source modules, `spicy_docs_citations`, `spicy_docs_persons`, `leaf_anchors.py`) to catch 0-edge orphans, duplicate concept URNs, disconnected WCC islands, dark `spicy-docs` supply (`omb_apportionments`, `opm_plumbook`, `ofac`, `senate_travel`, independent-agency rulemaking, `scorecards/`), and untapped RefSpec tables (`agency-registry-*`, `usc-section-moves`, `cfr-part-authorities`, `omb-control-numbers`, `executive-order-changes`).
2. **Respect privacy, citation-rigor, v2 migration & falsification walls:** Enforce `k >= 11` 2D closure, `audienceScope="enclave_private"` fail-closed `403`, `public_v0`/`public_v1` isolation, `spicyentities-v2` schemas (`ss-79jz`) over retiring v1, `strict`/`balanced` (`truncated=False`) `spicy_docs_citations` admission into `ASSERTED` edges, closed-roster-only `spicy_docs_persons` (never voter-file PII), conduit blocking on `dim-state`/`dim-county-*`, `IA-04` anti-sprawl folding (0 new standalone dashboards), and competing-explanation + placebo controls on every candidate insight. Never propose `owl:sameAs` collapse, `(legal_name, state)` auto-merges, or public composite "corruption/friction" scores.
3. **Route via deduplicated `tk` tickets:** Check existing open tickets across `.tickets/` first; keep edits strictly to `docs/context/warehouse-harvester.md` and route code/schema/UI work to owning pods with reproducible SQL/Parquet evidence and kill criteria.

---

## 10. Maintainer Notes & Boundaries

- **Enforceable vs. prose boundaries:** This skill states orchestration rules and runs structural checks (`audit_context_briefs.py`). Verified `dad_data` `main` commits are merged, pushed (`git push origin main`, never force-push), and pruned automatically after coordinator gates pass; it does not grant permission to publish to R2 (`publish.py --publish`), deploy Workers (`wrangler deploy`), push upstream `eavs_clc` PRs, or alter unrelated dirty files.
- **Single sources of truth:** Put coding rules in `docs/CODE_STYLE.md`, testing rules in `docs/TEST_PLANNING.md`, documentation rules in `docs/DOC_STANDARD.md`, data/integrity/insights rules in `docs/DATA_GUIDELINES.md`, and roster/scoring updates in `docs/context/SWARM_MISSION.md`.
- **Evidence limits:** Passing `audit_context_briefs.py` proves structural/link/anchor/leak compliance only, not runtime correctness, statistical accuracy, or visual UI fidelity.
