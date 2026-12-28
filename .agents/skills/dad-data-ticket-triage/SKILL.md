---
name: dad-data-ticket-triage
description: >-
  Full-lifecycle backlog triage for `dad_data` `.tickets/`: use the standalone
  pure-stdlib `scripts/tk_cluster.py` CLI (BM25 + TF-IDF + trigram similarity,
  file-seam hotspots, and dependency blast-radius graph) to audit duplicates,
  closed precedents, priority inversions, broken paths, personal home-path
  leaks, `eavs_clc` fork-pin drift, and `site/` <-> `tools/wait_time_poller/`
  seams, then apply the 9-verb triage workflow in plain-language User Value
  terms.
---

# `dad_data` Ticket Triage

Turn scattered `dad_data`, `site/`, `tools/`, and `eavs_clc` tickets under `.tickets/` into a deduplicated, privacy-safe, contract-verified, user-value-prioritized backlog using `scripts/tk_cluster.py` (pure Python stdlib core, out-of-repo cache under `$HOME/.cache/dad-data-ticket-search/`, zero network calls) and the `tk` CLI.

> **Pinned guides & rubric:** Align triage checks with `AGENTS.md` and all four pinned `dad_data` guides — `docs/CODE_STYLE.md`, `docs/DATA_GUIDELINES.md`, `docs/TEST_PLANNING.md`, and `docs/DOC_STANDARD.md`. For the 9-verb decision matrix, canonical ticket template, `P0`–`P4` calibration, 15 canonical flat tags, and copy-paste command cookbook, read [references/triage-actions-and-user-value-rubric.md](references/triage-actions-and-user-value-rubric.md).

## Mode Discipline: Audit-First vs. Execute

Choose the mode up front and never mutate `.tickets/` during an exploratory question:

- **Audit-First Mode (default):** When asked to *triage, review, find duplicates, prioritize, or inspect hygiene*, stay read-only. Run `sync`, `cluster`, `seams`, `impact`, and `hygiene`, validate claims against the live repo, and return structured findings plus an exact proposed `tk` command plan.
- **Execute Mode (explicit approval only):** Mutate `.tickets/` only when the user explicitly asks to apply changes or approves an audit plan. Apply edits through `tk` (plus minimal frontmatter updates where `tk` lacks a flag), re-run `sync`, `hygiene`, and `tk dep cycle`, and report the changelog.

### Hard Quarantines (Never Mutate or Close Without Explicit Confirmation)

1. **Active live work:** Tickets with `status: in_progress` backed by recent commits, active git worktrees (`git worktree list`), or live `site/` / `publish.py` rehearsal runs.
2. **Privacy and 3-rule data integrity:** Tickets tagged `privacy` (voter-PII refusal, `pii_policy.py`, `k >= 11` disclosure control, `wait_time_poller` allowlist, zero-leak guards) or `survey-quality` (changing no filed number without explanation; building no rate or finding on an inconsistent number). Never downgrade or close these without verified regression test proof.
3. **Open upstream `eavs_clc` PRs:** Tickets tagged `eavs-upstream` tracking PRs on `civictechdc/eavs_clc` (for example `#39`, `#40`, `#41`, `#42`, `#44`, `#45`). Never close them until the upstream PR is actually merged or superseded with recorded evidence.

## The 9-Verb Triage Workflow

Run `scripts/tk_cluster.py` first. It handles a missing or empty `.tickets/` directory gracefully (clean empty report, exit `0`), writes its incremental cache out-of-repo under `$HOME/.cache/dad-data-ticket-search/`, and runs with bare `python3 -S -B`.

```sh
SCRIPT=".agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py"
python3 -S -B "$SCRIPT" sync
python3 -S -B "$SCRIPT" cluster --threshold 0.35
python3 -S -B "$SCRIPT" seams --min-tickets 2
python3 -S -B "$SCRIPT" impact <ticket-id>
python3 -S -B "$SCRIPT" hygiene
```

Pass `--json` for structured output, `--repo-root <path>` to target another checkout, or `--cache-dir <path>` to override cache location. All scoring is 100% pure-stdlib deterministic BM25, smoothed TF-IDF, character trigram Jaccard, and disk-verified file-seam/dependency analysis.

1. **`close`:** Retire verified shipped, superseded, or out-of-scope work after checking `git log`, live files, CI status, and `closed_matches`. Record the commit SHA, file paths, or superseding ticket via `tk add-note <id> "..."` before `tk close <id>`. Never delete `.tickets/*.md` files.
2. **`merge`:** Consolidate duplicate or overlapping open tickets surfaced by `cluster`. Run `impact <dup>` first, pick one canonical survivor with the clearest user outcome, fold unique requirements and acceptance checks into the survivor, re-point downstream `deps`/`parent`/`links`, close absorbed tickets with `Merged into <canonical>: <reason>`, and verify zero cycles.
3. **`split`:** Carve oversized tickets along real delivery boundaries — for example, separating `read.py` ingestion fixes from `site/` rendering, `eavs-migration` native DDK ports from `eavs-upstream` PR polish, or pure-local test seams from live release rehearsals. Search first (`tk_cluster.py search`) so child slices do not duplicate existing tickets.
4. **`rewrite`:** Refresh stale, vague, or half-shipped tickets using the canonical User-Value template (plain-language User Outcome, exact `dad_data` / `eavs_clc:` target seams, privacy/3-rule check, and falsifiable acceptance criteria). Update title, body, and acceptance criteria together — do not bury reversed decisions only in `## Notes`.
5. **`reprioritize`:** Score every active ticket in plain-language User Value terms (`P0`–`P4`). Promote blockers causing transitive `P0`/`P1` inversions surfaced by `hygiene` (or replace false `deps` edges with `tk link`), and keep nice-to-have polish at `P2`–`P4`.
6. **`tag`:** Normalize every open ticket onto the 15 canonical flat `dad_data` tags (`ingestion`, `answers`, `publish`, `site`, `silver-intake`, `tools`, `survey-quality`, `privacy`, `contracts`, `eavs-migration`, `eavs-upstream`, `docs`, `ci`, `refactor`, `graph-insights`). Never invent colon-faceted tags or ML/GPU tags. Tickets tagged `graph-insights` from `expert-graph-explorer` must carry a reproducible witness query, keep the `"Unusual, not proven wrong"` label until primary-filing verification, and route edits to the owning pod.
7. **`wire-deps`:** Express real execution order with `tk dep <blocked> <blocker>` and non-blocking affinity with `tk link <a> <b>`. Always cross-check `impact <id>` for `site/` <-> `tools/wait_time_poller/` and `functions/`/`pyproject.toml` <-> `eavs_clc:` boundaries, and confirm `tk dep cycle` reports zero cycles.
8. **`create`:** File missing user-visible gaps (untracked PII bypass, `403` silent drop instead of graceful partition preservation, broken ODCS/DDK/DocSpec contract, `answers.py` non-determinism, missing `wording.json` explanation, or fork-pin drift) only after running `tk_cluster.py search "<query>" --status all` to rule out duplicates and closed precedents.
9. **`quarantine`:** Flag protected tickets (active `in_progress` worktrees/rehearsals, `privacy`, `survey-quality`, open `eavs-upstream` PRs) as read-only observations in the report and leave their YAML state untouched until explicitly cleared.

## Ground-Truth Validation Checklist

Before finalizing any recommendation:

- **Privacy & disclosure:** Verify `read.py` fail-closed voter-PII refusal, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py` 2-ring policy, `k >= 11` disclosure control, `tools/wait_time_poller/` positive allowlist, and zero literal home-path leaks.
- **3-rule survey integrity:** Verify against `sources/survey_*`, `answers/assets/{corrections,upstream_errata,doubtful_numbers,table_corrections,check_tests,state_files}.csv`, and `scripts/run_check_tests.py`.
- **`eavs_clc` split:** Keep `eavs-migration` (unpinning `eavs @ mikewolfd/eavs_clc@b670ddbd07` into native `dad_data` DDK `functions/{notice_reason_shares,state_survey_ratios,precinct_towns,eric_membership}`, carried-over catalog tables, `moved_rows.csv`, `wait_times_ingest.py`) distinct from `eavs-upstream` (keeping sibling `$HOME/Work/eavs_clc` minimal and upstream-ready).
- **Graceful `403` degradation:** Confirm upstream refusals preserve prior verified partition rows with explicit warning annotations and retained refusal evidence rather than dropping data or triggering paid routes.
- **Cross-pod & CI checks:** Check `.github/workflows/{check,site,survey,tools}.yml`, `.github/actions/docspec/`, `site/src/normalize.ts`, `site/src/data/feeds.json`, and `site/e2e/` whenever a seam touches both ingestion/tools and `site/`.

## Reference Index

- [scripts/tk_cluster.py](scripts/tk_cluster.py) — Standalone pure-stdlib `sync`, `search`, `cluster`, `seams`, `impact`, and `hygiene` CLI with out-of-repo incremental cache.
- [scripts/test_tk_cluster.py](scripts/test_tk_cluster.py) — Pure-stdlib `unittest` suite with empty-backlog, cache recovery, seam, cross-pod, and planted negative-control hygiene tests.
- [references/triage-actions-and-user-value-rubric.md](references/triage-actions-and-user-value-rubric.md) — 9-verb decision matrix, ticket template, `P0`–`P4` rubric, 15 canonical flat tags, quarantines, and `tk` command cookbook.
