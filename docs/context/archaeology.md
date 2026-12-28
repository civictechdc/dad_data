# Branch, Worktree & Dead-Code Archaeology Brief (`docs/context/archaeology.md`)

- **Owned paths:** `docs/context/archaeology.md` (read-only forensics over git refs, worktrees, and orphan/dead-code surfaces; routes fixes via `open` `tk` tickets)
- **Last verified commit:** `e69e15d` (2026-12-28)
- **Expert pod:** `expert-archaeologist`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [SWARM_MISSION.md](SWARM_MISSION.md) · [tools.md](tools.md) · [site.md](site.md) · [ingestion.md](ingestion.md)

## Mental Model

`expert-archaeologist` maps every branch, worktree, stash, and unreferenced code surface in `dad_data` before anyone prunes, merges, or rewrites history.
Each ref is classified into one of three buckets: **(a)** already merged/superseded on `main` (or `origin/main`), **(b)** active unmerged work or orphan salvage candidate with exact commit SHAs and file paths, or **(c)** active swarm `share` worktree (**hands off**).
Static AST and reference sweeps check root Python, `functions/`, `shared/`, `sources/`, `answers/`, `site/`, and `tools/` for orphaned scripts, dark tests, and transitively unreachable helpers—cross-checking unmerged salvage commits so live callers on feature branches are never falsely flagged.
Every actionable salvage or dead-code finding is filed as an `open` `tk` ticket routed to the owning domain pod (or coordinator for `main` reconciliation).
This specialist never deletes worktrees, never runs `git branch -D`, never mutates foreign branches or dirty user files, and never commits `.tickets/` or local user paths.

## Architecture & Key Anchors

### Branch & Worktree Inventory (`HEAD` `e69e15d`, 15 worktrees, 0 stashes, 0 tags)

| Ref / Worktree | Tip SHA | Status vs `main` (`e69e15d`) | Dirty State | Class & Action |
| --- | --- | --- | --- | --- |
| `main` (`$HOME/Work/dad_data`) | `e69e15d` | Ahead 2 (`1c8149b`, `e69e15d`), **behind 6** vs `origin/main` (`97f9619`) | Clean | Reconcile with `origin/main` (`seaadd-hcvx`); zero file overlap with local docs/skills commits |
| `fix/pr135-polish` (`<tmp-wt>/pr135_polish_wt`) | `97f9619` | Exact match to `origin/main` (+6 ahead / -2 behind local `main`) | Clean tracked; gitignored `out/`, `work/`, caches | **(a) Merged on `origin/main`**; wait until local `main` merges `97f9619`, then safe for `git branch -d` |
| `feat/silver-gold-rollup-cli` (`<tmp-wt>/wt_g1_rollup`) | `5050d1a` | +1 ahead of `origin/main` (`97f9619`), +7 ahead of local `main` | Clean tracked; gitignored `r2_silver_intake` caches | **(b) Active unmerged salvage** (`seaadd-zhtf`): Silver-to-Gold DuckDB rollup CLI + 10-gate tests (+3,897L) |
| `origin/claude/project-thread-7wsmvz` | `77f30bb` | +4 ahead of local `main`; ancestor of `origin/main` via `4ef242b` | Remote ref | **(a) Merged on `origin/main`** (`65d170d`, `1eb9e9e`, `568cb67`, `77f30bb`); superseded once local `main` syncs |
| `origin/claude/project-thread-n2zcop` | `53b8efe` | Ancestor of `main` (198 behind, 0 ahead) | Remote ref | **(a) Merged/superseded on `main`**; safe for remote prune when user cleans old threads |
| 12 `swarm-*-dad-data` worktrees | `e69e15d` | All 12 `share` worktrees spawned from `e69e15d` | Active workers | **(c) Active swarm worktrees — hands off!** |

### Unmerged Commit Payloads Worth Rescuing

- **On `origin/main` (`97f9619`, missing from local `main` `e69e15d`):** `65d170d` (ND empty voters & whole county/state totals in `answers/tables/`), `1eb9e9e` & `97f9619` (Milwaukee R2 mirror + S3 XML 403 `robots.txt` fix in `read.py` & `sources/voting_places_2026.json`), `568cb67` (truthful check-test metrics & hidden rates across `answers/assets/check_tests.csv`, `scripts/run_check_tests.py`, and `site/src/`), `77f30bb` (`sources/survey_totals.sql` county rule fix), merged via `4ef242b`.
- **On `feat/silver-gold-rollup-cli` (`5050d1a`, not on `origin/main` or `main`):** adds `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py` (2,749L) and `tools/r2_silver_intake/tests/test_build_silver_gold_rollups.py` (1,148L), building 4 single-file Tier-C mirror Parquets (`silver_cvr_county_forensics_rollup`, `silver_cvr_ballot_method_rollup`, `silver_enr_ballot_mode_rollup`, `silver_coverage_rollup`) + `mirror_manifest.json` atop `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge.py:enforce_trust_reconciliation` with 10 fail-closed gates and two-sided `k >= 11` 2D suppression (zero home-path leaks).

### Verified Dead-Code & Orphan-Script Anchors (`e69e15d`)

- `tools/r2_silver_intake/r2_silver_intake/common.py:L179-L993` (993L) — **346L transitively dead across 11 legacy connector defs** (`CompanionPaths`, `paths_for`, `assert_tier_a_url_safe`, `project_allowlist_columns`, `_validate_downloaded_bytes`, `fetch_with_content_guard`, `fetch_socrata_paginated`, `fetch_arcgis_paginated`, `load_env_key`, `normalize_state_abbr`, `normalize_county_fips`); zero callers in `r2_silver_intake` or `5050d1a`.
- `tools/r2_silver_intake/r2_silver_intake/io_utils.py:L254-L650` (696L) — **321L transitively dead across 13 legacy `eavs_clc` helpers** (`find_zip_member`, `coerce_arrow_int`, `normalize_year_state_keys`, `clean_opt_str_scalar`, `clean_opt_str`, `nonneg_float`, `col_nonneg`, `extract_value`, `safe_rate`, `parse_nonneg_int`, `is_exact_int_array`, `parse_acs_b29001_dat`, `federal_general_election_day`); zero callers in `r2_silver_intake` or `5050d1a`.
- **Six isolated dead helpers (104L total, zero callers in repo or `5050d1a`):** `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:fetch_json_url` (`L344-L378`), `tools/r2_silver_intake/r2_silver_intake/cli/audit_silver_outputs.py:_audit_parquet_receipt` (`L935-L982`), `tools/r2_silver_intake/r2_silver_intake/cli/promote_h1_ring0.py:_extract_parquet_source_keys` (`L303-L306`), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:_load_dominion_event_metadata` (`L3693-L3702`), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:open_text_lines_from_bytes` (`L4728-L4730`), and `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py:_normalize_excel_sheet_df` (`L1240-L1243`).
- `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L) — complete 50M-row-safe `ddk.table_compare` + DuckDB fallback diff module (`tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:ReplayDiffResult`), referenced **only** by `tools/r2_silver_intake/tests/test_canary_conservation.py` with zero production CLI callers or README entries (`seaadd-ao4v`).
- **Confirmed healthy (not dead):** all 24 `site/` test files are wired into `site/package.json`; root Python (`read.py`, `answers.py`, `publish.py`, `scripts/run_check_tests.py`), `functions/`, `shared/`, `sources/`, and `answers/` have zero orphaned files or dead top-level helpers; `site/scripts/build_zip_lookup.py`, `site/scripts/match_districts.py`, and `site/scripts/build_county_districts.py` are manual offline regeneration scripts for live `site/src/data/zip_places.csv` and `site/src/data/county_districts.csv` (note: `build_zip_lookup.py` docstring still cites legacy `companions.crosswalks.hud_zip`).

## Invariants & Gotchas

- **Read-only on foreign state:** Never run `git branch -D`, `git worktree remove`, `git reset`, or `git clean` on foreign branches, non-swarm temp worktrees, or active `swarm-*-dad-data` worktrees. Only safe `git branch -d` after coordinator/user confirms merge.
- **Check `origin/main` separately from local `main`:** `git log main..<branch>` misses commits already merged on `origin/main` when local `main` has diverged (`e69e15d` is ahead 2 / behind 6 vs `origin/main` `97f9619`). Always compare both `main` and `origin/main` with `git merge-base --is-ancestor`.
- **Cross-check unmerged salvage before declaring dead code:** Always scan `5050d1a` (and any future unmerged feature tip) before marking `r2_silver_intake` helpers unreachable, and verify `tools/nc_mail_arrival/helpers.py` uses its own local copies rather than importing from `r2_silver_intake`.
- **God-file ratchet on salvaged code:** `build_silver_gold_rollups.py` on `5050d1a` is 2,749L; salvaging it verbatim would introduce a new `> 1,000`L monolith violating [CODE_STYLE.md](../CODE_STYLE.md#7-refactoring-file-sizing--module-structure). Modularize into cohesive sibling modules when landing.
- **Zero path or `.tickets/` leaks:** Redact temp worktree directories (never commit literal user home directories, tilde-home shortcuts, or raw machine-local temp paths) and point `tk` at `$HOME/Work/dad_data/.tickets` via shell env `TICKETS_DIR` without staging `.tickets/`.
- **Don't misclassify manual regeneration or design-system previews:** `site/scripts/*` regenerate checked-in Census/HUD CSVs, and `site/design/design-system/components/*/preview.html` are standalone visual docs—neither is dead production code.

## DI Seams & Test Surface

- **Read-only git forensics commands:**
  - `git worktree list && git branch -a -vv && git stash list`
  - `git rev-list --left-right --count main...origin/main`
  - `git merge-base --is-ancestor <ref> main && git merge-base --is-ancestor <ref> origin/main`
- **Brief & ticket hygiene verification:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py --repo-root "$HOME/Work/dad_data" hygiene`
- **Salvage verification boundary (for owning pod `expert-silver-tools`):**
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked ruff check . && uv run --directory tools/r2_silver_intake --locked ruff format --check . && EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Branch pruning discipline | Classify read-only; defer deletion until `main` merges `origin/main` and user/coordinator approves `git branch -d` | Running `git branch -D` or removing temp worktrees during Wave 1 — risks destroying unmerged `5050d1a` or active work | [SWARM_MISSION.md](SWARM_MISSION.md) §5 |
| Dead-code triage | Require transitive AST + cross-branch (`5050d1a`) reachability proof before ticketing | Grepping single-file exports (flags valid TypeScript types and manual `site/scripts/*` builders) | `site/scripts/build_zip_lookup.py` · `site/package.json` |
| Orphaned `replay_diff.py` | Ticket explicit wire-or-retire decision (`seaadd-ao4v`) to `expert-silver-tools` | Blind deletion — risks discarding a tested 50M-row-safe `ddk.table_compare` release guard | `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` |
| Worktree path hygiene | Track non-swarm worktrees by branch + redacted `<tmp-wt>/...` labels | Recording raw temp directories or expanded user home paths — leaks machine-local paths into docs | [DOC_STANDARD.md](../DOC_STANDARD.md) §5 |

## Refactor Backlog

- **`seaadd-hcvx` (P1, coordinator):** Reconcile local `main` (`e69e15d`+) with `origin/main` (`97f9619`) so Milwaukee R2/robots fixes, ND totals, survey checks, and `site/` hidden-rate fixes land on `main`; then retire merged `fix/pr135-polish` and `origin/claude/project-thread-{7wsmvz,n2zcop}`.
- **`seaadd-zhtf` (P1, `expert-silver-tools`):** Salvage `feat/silver-gold-rollup-cli` (`5050d1a`) onto reconciled `main`, splitting the 2,749L `build_silver_gold_rollups.py` CLI below the 1,000L ratchet and documenting it in `tools/r2_silver_intake/README.md` + `docs/context/tools.md`.
- **`seaadd-ezek` (P2, `expert-silver-tools`):** Prune 771L of verified unreachable legacy helpers across `tools/r2_silver_intake/r2_silver_intake/common.py` (346L), `io_utils.py` (321L), and 6 isolated CLI/adapter defs (104L).
- **`seaadd-ao4v` (P2, `expert-silver-tools`):** Wire `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L) into `audit_silver_outputs.py` / `publish_silver_release.py`, or retire it if superseded.
