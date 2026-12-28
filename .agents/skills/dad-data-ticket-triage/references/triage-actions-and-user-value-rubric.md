# `dad_data` Triage Actions, Tags & User-Value Rubric

## 1. Decision Matrix Across the 9 Triage Verbs

| Observed Condition | Verb | Required Check & Safety Rule |
| --- | --- | --- |
| Live code, `git log`, CI, or `closed_matches` prove work shipped, was superseded, or is invalid | **`close`** | Check `impact <id>` first; record commit SHA, file paths, or superseding ticket via `tk add-note`; never delete `.tickets/*.md`; respect hard quarantines |
| Two or more open tickets cover the same defect, table, or seam | **`merge`** | Pick 1 canonical survivor; fold unique acceptance checks and notes; re-point `deps`, `parent`, and `links`; close absorbed tickets with `Merged into <id>: <reason>` |
| Ticket bundles unrelated surfaces (`read.py` + `site/`, `eavs-migration` + `eavs-upstream`, or code + live release) | **`split`** | Search first so splits avoid duplicates; carve into independent vertical slices; link with `--parent` and `tk dep <later> <earlier>` |
| Valid ticket has vague prose, stale line/path refs, missing User Outcome, or reversed body vs. notes | **`rewrite`** | Rewrite using the canonical template (§2); update title, body, and acceptance criteria together so cold readers follow current intent |
| Speculative cleanup outranks live bugs, or a `P0`/`P1` depends on a lower-priority blocker | **`reprioritize`** | Apply the `P0`–`P4` calibration (§3); promote real blockers (or convert false `deps` into `tk link`) until `hygiene` reports zero inversions |
| Ticket uses non-canonical, aliased, colon-faceted, or missing tags | **`tag`** | Map strictly to the 15 canonical flat tags (§4); keep `tk ls -T <tag>` clean and unambiguous |
| Execution order or cross-pod dependency is missing, inverted, or cyclic | **`wire-deps`** | Use `tk dep <blocked> <blocker>` only for hard prerequisites and `tk link` for related work; check cross-pod seams and run `tk dep cycle` |
| Live audit finds an untracked user-facing bug, PII/3-rule gap, or broken contract | **`create`** | Run `tk_cluster.py search "<topic>" --status all` first to prevent duplicates and rediscovering closed precedents; include canonical tags and falsifiable acceptance checks |
| Ticket is `in_progress` with active work/rehearsal, `privacy`, `survey-quality`, or open `eavs-upstream` PR | **`quarantine`** | Log read-only observations in the triage report; do not mutate priority, tags, or status without explicit user authorization |

---

## 2. Canonical `dad_data` User-Value Ticket Template

Keep valid `tk` frontmatter, flat canonical tags, and `$HOME/...` (never personal home directory paths):

```markdown
---
id: <id>
status: open
deps: [<blocking-id>]
links: [<related-id>]
created: <ISO-8601-UTC>
type: bug|feature|task|epic|chore
priority: 0|1|2|3|4
parent: <optional-epic-id>
tags: [<canonical-tag>, ...]
---
# [<primary-tag>] <Plain-language outcome> — <concrete seam>

**User Outcome:** In 1–2 plain, jargon-free sentences, explain who benefits (voters, journalists, election officials, partner analysts, or maintainers) and what visibly gets safer, clearer, or more reliable for them.

**Scope, Seams & Guardrails:**
- **Target Seams:** Repo paths (`read.py`, `answers.py`, `site/src/normalize.ts`, etc.) or `eavs_clc:<path>` for sibling fork refs.
- **Privacy & 3-Rule Check:** Confirms fail-closed PII refusal, `k >= 11` disclosure control, `wait_time_poller` allowlist, and no unrecorded edits or derived rates on inconsistent filed numbers.
- **Degradation & Contracts:** Upstream `403` refusals preserve prior verified partition rows with explicit warnings; ODCS/ODPS/DDK/DocSpec contracts stay deterministic.

## Acceptance Criteria

- [ ] Reproducing test (plus a planted negative control for any guard, validator, or privacy check) fails before and passes after.
- [ ] Affected checks pass (`pytest`, `ruff`, `site/` tests/Playwright `site/e2e/`, `scripts/run_check_tests.py`, or workflow-equivalent checks).
- [ ] Zero literal personal home paths; `tk_cluster.py hygiene` reports zero violations on this ticket.
```

---

## 3. User-Value Priority Calibration (`P0`–`P4`)

| `priority` | Meaning | `dad_data` Calibration Examples |
| --- | --- | --- |
| **`0` (`P0` Critical)** | Immediate privacy, integrity, or live-site failure | Voter-PII exposure or privacy boundary bypass (`read.py` / `pii_policy.py` / `wait_time_poller` allowlist); `k < 11` disclosure leak; silent data corruption violating the 3-rule mandate (changing a filed number without explanation or building rates/findings on an inconsistent number); live catalog/R2 release corruption or broken atomic pointer swap; broken `site/` production rendering hiding data caveats or crashing live pages |
| **`1` (`P1` High)** | Broken automation, contracts, fork-pin blockers, or silent partial drops | Failing CI (`.github/workflows/{check,site,survey,tools}.yml`); broken ODCS/DDK/DocSpec contract or `answers.py` non-determinism; blocking `eavs-migration` work to unpin `eavs @ mikewolfd/eavs_clc@b670ddbd07` into native DDK; upstream PR drift in `eavs_clc`; broken `site/` <-> `tools/wait_time_poller/` shared seam (`site/src/normalize.ts` / `site/src/data/feeds.json`); silent data drop on `403` instead of graceful partition preservation |
| **`2` (`P2` Medium)** | Bounded reliability, clarity, coverage, or refactoring gains | Scoped god-file decomposition (`read.py`, `tools/r2_silver_intake`, `site/src/server/data-service.ts`); unit test coverage and planted negative controls; `site/` UX clarity; `eavs-upstream` PR polish; missing `wording.json` or `columns.json` plain-language explanations |
| **`3` (`P3` Low)** | Minor cleanup or deferred polish | Small non-blocking doc wording tweaks, low-impact refactor follow-ups, minor visual spacing |
| **`4` (`P4` Parked)** | Exploratory or externally blocked ideas | Future ideas awaiting partner datasets, upstream schema milestones, or explicit product pull |

**Transitive Blocker Rule:** If an open `P0` or `P1` ticket depends directly or transitively on an open `P2`–`P4` ticket, `tk_cluster.py hygiene` flags a `priority_inversion`. Either promote the blocker to match the highest dependent priority (noting `Promoted: unblocks <id>`) or remove the non-blocking `deps` edge (`tk undep`) and replace it with `tk link`.

---

## 4. Canonical Flat Tag Taxonomy (15 Tags)

Use flat lowercase kebab-case tags only — never invent colon facets or unrelated tags. Every open ticket needs at least one tag from this list:

| Tag | Owning Surface & Paths |
| --- | --- |
| `ingestion` | `read.py`, `sources/` (excluding `survey_*`), `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json` |
| `answers` | `answers.py`, `answers/tables/`, `answers/contracts/`, `answers/sources.json`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json` |
| `publish` | `publish.py`, `catalog.json`, `publishers.json`, `expected_changes.json`, live release pointer, R2 mirrors |
| `site` | `site/**` (React/TS/Vite/Express/static build, `site/src/server/data-service.ts`, `site/src/server/findings.ts`, `site/src/server/topic-pages.ts`, `site/src/client/components/Charts.tsx`, `site/src/normalize.ts`, `site/src/data/feeds.json`, Playwright `site/e2e/`) |
| `silver-intake` | `tools/r2_silver_intake/**` (adapters, ODCS gate, R2 silver release publisher) |
| `tools` | `tools/voter_panel_partner_kit/`, `tools/nc_mail_arrival/`, `tools/survey_error_evidence/`, `tools/wait_time_poller/` |
| `survey-quality` | `sources/survey_*`, `answers/assets/{corrections,upstream_errata,doubtful_numbers,table_corrections,check_tests,state_files}.csv`, `scripts/run_check_tests.py`, 3-rule inconsistency/errata checks |
| `privacy` | Fail-closed voter-PII refusal in `read.py`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py` 2-ring policy, `k >= 11` disclosure control, `wait_time_poller` positive allowlist, zero-leak guards |
| `contracts` | ODCS / ODPS / DDK / DocSpec schema and function contracts |
| `eavs-migration` | Migrating custom `eavs_clc` fork code/tables natively into DDK `dad_data` (unpinning `eavs @ mikewolfd/eavs_clc@b670ddbd07`: `functions/{notice_reason_shares,state_survey_ratios,precinct_towns,eric_membership}`, carried-over catalog tables, `moved_rows.csv`, `wait_times_ingest.py`) |
| `eavs-upstream` | Keeping sibling `$HOME/Work/eavs_clc` minimal and close to upstream `civictechdc/eavs_clc`; polishing and submitting upstream PRs (e.g. `#39`, `#40`, `#41`, `#42`, `#44`, `#45`) |
| `docs` | `README.md`, `AGENTS.md`, `docs/`, `docs/context/` |
| `ci` | `.github/workflows/{check,site,survey,tools}.yml`, `.github/actions/docspec/` |
| `refactor` | God-file decomposition, DI seams, DRY consolidation |
| `graph-insights` | Candidate data/voting irregularities, contradiction cycles, quality defects, missing links, and insight leads from `expert-graph-explorer` (`docs/context/graph-explorer.md`); requires reproducible witness query, `"Unusual, not proven wrong"` label until primary-filing verification, and routing to the owning pod |

---

## 5. Hard Quarantines & Evidence Standards

- **Active `in_progress` / live rehearsals:** Verify `git worktree list` and recent git commits before touching any `in_progress` ticket or anything mid-run under `site/` or `publish.py`.
- **`privacy` and `survey-quality`:** Closing or downgrading requires a linked regression test proving the boundary or 3-rule invariant holds (not prose alone).
- **`eavs-upstream`:** Keep open until the referenced PR on `civictechdc/eavs_clc` is merged or explicitly superseded with evidence; never close just because `dad_data` migrated locally.

---

## 6. Safe `tk` & `tk_cluster.py` Command Cookbook

`tk_cluster.py` uses pure Python stdlib and writes cache data only under `$HOME/.cache/dad-data-ticket-search/<repo-hash>/index.json`. Empty or missing `.tickets/` directories succeed with exit `0`.

```sh
SCRIPT=".agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py"

# 1. Incremental sync (safe on empty/missing .tickets/)
python3 -S -B "$SCRIPT" sync --json

# 2. Check duplicates, closed precedents, and shared file-seam hotspots
python3 -S -B "$SCRIPT" cluster --threshold 0.35 --json
python3 -S -B "$SCRIPT" seams --min-tickets 2

# 3. Search before filing new tickets (pure-stdlib BM25 + TF-IDF + trigram similarity)
python3 -S -B "$SCRIPT" search "wait time poller normalize" --status all --top 8

# 4. Inspect blast radius and cross-pod boundaries before closing/splitting/demoting
python3 -S -B "$SCRIPT" impact <ticket-id>

# 5. Audit tags, acceptance criteria, transitive P0/P1 inversions, broken paths, leaks, fork-pin reminders
python3 -S -B "$SCRIPT" hygiene --json

# 6. Run unit tests (pure stdlib unittest)
python3 -m unittest discover -s .agents/skills/dad-data-ticket-triage/scripts -p 'test_*.py' -v

# 7. Apply approved mutations via tk and re-verify graph
tk add-note <id> "Merged into <canonical-id>: same underlying seam."
tk close <id>
tk dep <downstream-id> <canonical-id>
tk undep <downstream-id> <old-id>
tk link <id-a> <id-b>
tk dep cycle
tk ready
```
