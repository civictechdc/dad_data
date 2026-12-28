# Branch, Worktree & Dead-Code Archaeology Brief (`docs/context/archaeology.md`)

- **Owned paths:** `docs/context/archaeology.md` (read-only forensics over git refs, worktrees, and orphan/dead-code surfaces; routes fixes via `open` `tk` tickets)
- **Last verified commit:** `bbbd69b` (2026-12-28)
- **Expert pod:** `expert-archaeologist`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [SWARM_MISSION.md](SWARM_MISSION.md) · [tools.md](tools.md) · [site.md](site.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`expert-archaeologist` maps every branch, worktree, stash, and unreferenced code surface in `dad_data` (and cross-repo branch hazards in sibling `$HOME/Work/eavs_clc`) before anyone prunes, merges, or rewrites history.
Each ref is classified into one of three buckets: **(a)** already merged/superseded on `main` (0 unmerged commits), **(b)** active unmerged work or cross-repo salvage hazard with exact SHAs and file paths, or **(c)** active swarm `share` worktree (**hands off**).
Static AST and import-graph sweeps check root Python, `functions/`, `shared/`, `sources/`, `answers/`, `site/`, and `tools/` for orphaned files, dark tests, and transitively unreachable or test-only helpers.
Every confirmed high-signal dead-code or salvage finding is filed as an `open` `tk` ticket routed to the owning pod.
This specialist never deletes worktrees, never runs `git branch -D`, never mutates foreign branches or dirty user files, and never commits `.tickets/` or local user paths.

## Architecture & Key Anchors

### Branch & Worktree Inventory (`HEAD` `bbbd69b`, 14 worktrees, 0 stashes, 0 tags)

| Ref / Worktree | Tip SHA | Status vs `main` (`bbbd69b`) | Dirty State | Class & Action |
| --- | --- | --- | --- | --- |
| `main` (`$HOME/Work/dad_data`) | `bbbd69b` | Exact match to `origin/main` (`0` ahead / `0` behind); `5050d1a`, `abb4c26`, `97f9619` all ancestors | Clean tracked; untracked `.tickets/` | Reconciled; Wave 1 `fix/pr135-polish` and `feat/silver-gold-rollup-cli` branches/worktrees already pruned |
| `origin/claude/project-thread-7wsmvz` | `77f30bb` | **29 behind, 0 ahead** of `main` (ancestor via `4ef242b`) | Remote ref | **(a) Merged on `main`** (0 unmerged commits); safe for remote prune when user cleans old threads |
| `origin/claude/project-thread-n2zcop` | `53b8efe` | **227 behind, 0 ahead** of `main` (ancestor) | Remote ref | **(a) Merged on `main`** (0 unmerged commits); safe for remote prune in `dad_data` **only** (see `eavs_clc` guard below) |
| 13 Wave 2 `swarm-*-dad-data` worktrees | `bbbd69b` | All 13 `share` worktrees spawned from `bbbd69b` | Active workers | **(c) Active swarm worktrees — hands off!** |

### Cross-Repo Branch Hazard (`$HOME/Work/eavs_clc`, `main` `7150dac`)

- **DO NOT prune `eavs_clc`'s `origin/claude/project-thread-n2zcop` (`76fff60`, 15 ahead / 8 behind `7150dac`) until `seeufdd-so92` lands:** despite sharing the same branch name as `dad_data`'s merged `53b8efe`, `eavs_clc` `76fff60` is the **sole surviving ref** holding `eavs_clc/eavs/assets/moved_rows.csv` (3,813L, SHA-256 `2b8a8c5633d2270d72d37e06deae1f0a9fad692c9d6b9133aaa332edbe354a7d`), absent from both `7150dac` and `652605c` and required by `tools/survey_error_evidence/README.md` (`L12`) and `tools/survey_error_evidence/evidence.py:moved_rows` (`L465`, `L568`).
- Two other unmerged 1-commit prototypes remain on `eavs_clc` remotes: `origin/claude/project-thread-doqm01` (`f924b29`, 1 ahead / 241 behind) and `origin/claude/project-thread-k3fp9z` (`bd0b605`, 1 ahead / 125 behind).

### Verified Dead-Code & Orphan-Script Anchors (`bbbd69b`)

- **Newly landed Silver-to-Gold rollup CLI (`5050d1a` + `abb4c26`, `seaadd-zhtf`):** `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py` (2,886L; `tools/r2_silver_intake/tests/test_build_silver_gold_rollups.py` 1,446L) has all 33 functions/classes reachable from `main()` and zero unused CLI flags/args, but leaves **4 dead compiled regex constants (8L)** at `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:L257-L264` (`_RCV_RANK_RE`, `_RCV_RANK_1_RE`, `_RCV_EXHAUST_SEL_RE`, `_COMBINED_RESIDUAL_SEL_RE`, superseded by inline DuckDB SQL regexes at `L1044-L1090`), exceeds the 1,000L god-file cap, and is the sole executable CLI missing from `tools/r2_silver_intake/README.md`.
- **Newly audited `site/src/` (`seaw5dd-1te0`):** zero orphaned files across 123 TS/TSX/CSS files (139 total under `site/src/`), 14 `site/src/data/` files, and 4 `site/public/` assets (`site/src/static/sources.ts` is live via `site/vite.config.ts` static alias), and all 25 test/E2E files are wired in `site/package.json`. Confirmed **66L of dead or test-only code** (75L with JSDoc) in `site/src/server/`:
  - Zero refs (prod or test): `site/src/server/offices.ts:readOfficeSentinels` (`L166-L178`, 13L — duplicated inline by `site/src/server/offices.ts:readCounts` at `L184-L201`), `site/src/server/analytics.ts:STATISTICAL_COUNTY_ROLLUP_STATES` (`L4`) & `site/src/server/analytics.ts:STATEWIDE_EAVS_ONLY_STATES` (`L8`), and `site/src/server/topic-pages.ts:NEVER` (`L98`, in a 1,185L file).
  - Test-only (0 prod refs): `site/src/server/analytics.ts:EAVS_SENTINEL_LABELS` (`L79-L84`, 6L — overlaps live `site/src/server/missing.ts:MISSING_LABEL`), `site/src/server/analytics.ts:describeTwoGroupShift` (`L413-L439`, 27L), and `site/src/server/analytics.ts:formatPer100` (`L479-L495`, 17L).
- **Existing `r2_silver_intake` dead code (re-verified unchanged at `bbbd69b`, `seaadd-ezek` & `seaadd-ao4v`):**
  - `tools/r2_silver_intake/r2_silver_intake/common.py:L179-L993` (993L) — 346L transitively dead across 11 legacy connector defs (`CompanionPaths`, `paths_for`, `assert_tier_a_url_safe`, `project_allowlist_columns`, `_validate_downloaded_bytes`, `fetch_with_content_guard`, `fetch_socrata_paginated`, `fetch_arcgis_paginated`, `load_env_key`, `normalize_state_abbr`, `normalize_county_fips`).
  - `tools/r2_silver_intake/r2_silver_intake/io_utils.py:L254-L650` (696L) — 321L transitively dead across 13 legacy `eavs_clc` helpers (`find_zip_member`, `coerce_arrow_int`, `normalize_year_state_keys`, `clean_opt_str_scalar`, `clean_opt_str`, `nonneg_float`, `col_nonneg`, `extract_value`, `safe_rate`, `parse_nonneg_int`, `is_exact_int_array`, `parse_acs_b29001_dat`, `federal_general_election_day`).
  - Six isolated dead helpers (104L total): `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:fetch_json_url` (`L344-L378`), `tools/r2_silver_intake/r2_silver_intake/cli/audit_silver_outputs.py:_audit_parquet_receipt` (`L935-L982`), `tools/r2_silver_intake/r2_silver_intake/cli/promote_h1_ring0.py:_extract_parquet_source_keys` (`L303-L306`), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:_load_dominion_event_metadata` (`L3693-L3702`), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:open_text_lines_from_bytes` (`L4728-L4730`), and `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py:_normalize_excel_sheet_df` (`L1240-L1243`).
  - `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L, `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:ReplayDiffResult`) — referenced only by `tools/r2_silver_intake/tests/test_canary_conservation.py` with zero CLI callers or README entries (`seaadd-ao4v`).
- **Confirmed clean (not dead):** Wave 1 split `tools/r2_silver_intake/r2_silver_intake/intake/gold_bridge.py` (48L facade + 4 sibling modules) has zero dead symbols; root Python, `functions/`, `shared/`, `sources/`, and `answers/` have zero orphaned files; `site/scripts/build_zip_lookup.py`, `site/scripts/match_districts.py`, and `site/scripts/build_county_districts.py` are offline Census/HUD regenerators for live `site/src/data/{zip_places,county_districts}.csv` (`build_zip_lookup.py` docstring still cites legacy `companions.crosswalks.hud_zip`).

## Invariants & Gotchas

- **Read-only on foreign state:** Never run `git branch -D`, `git worktree remove`, `git reset`, or `git clean` on foreign branches or active `swarm-*-dad-data` worktrees. Only safe `git branch -d` / remote prune with explicit user approval.
- **Same thread branch name ≠ same merge status across repos:** `dad_data`'s `origin/claude/project-thread-n2zcop` (`53b8efe`) has 0 unmerged commits, whereas `eavs_clc`'s `origin/claude/project-thread-n2zcop` (`76fff60`) has 15 unmerged commits including the only copy of `moved_rows.csv` (`seeufdd-so92`). Always check `git merge-base --is-ancestor` per repo independently.
- **Check Vite aliases before flagging `site/src/static/` exports:** `site/vite.config.ts` swaps `site/src/server/sources.ts` for `site/src/static/sources.ts` during static builds, so exports in `site/src/static/sources.ts` appear unimported to naive AST scanners despite being live production code.
- **Zero path or `.tickets/` leaks:** Never commit literal local home directories, tilde shortcuts, or raw machine-local temp paths; point `tk` at `$HOME/Work/dad_data/.tickets` via shell env `TICKETS_DIR` without staging `.tickets/`.
- **Don't misclassify manual regeneration or design-system previews:** `site/scripts/*` regenerate checked-in Census/HUD CSVs, and `site/design/design-system/components/*/preview.html` are standalone visual docs—neither is dead production code.

## DI Seams & Test Surface

- **Read-only git forensics commands (both repos):**
  - `git worktree list && git branch -a -vv && git stash list`
  - `git rev-list --left-right --count main...origin/main`
  - `git merge-base --is-ancestor <ref> main && git -C "$HOME/Work/eavs_clc" rev-list --left-right --count 7150dac...origin/claude/project-thread-n2zcop`
- **Brief & ticket hygiene verification:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py --repo-root "$HOME/Work/dad_data" hygiene`
- **Owning-pod verification after dead-code cleanup:**
  - `cd site && npm run typecheck && npm run test:unit` (`seaw5dd-1te0`)
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked ruff check . && uv run --directory tools/r2_silver_intake --locked ruff format --check . && EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest` (`seaadd-zhtf`, `seaadd-ezek`, `seaadd-ao4v`)

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Cross-repo thread-branch pruning | Verify per-repo ancestry; protect `eavs_clc` `76fff60` until `seeufdd-so92` vendors `moved_rows.csv` | Bulk-deleting `origin/claude/project-thread-n2zcop` across repos — would orphan `tools/survey_error_evidence/evidence.py:moved_rows` | [eavs-upstream.md](eavs-upstream.md) · `seeufdd-so92` |
| Dead-code triage | Require transitive import/AST reachability + Vite-alias awareness before ticketing; bundle tiny dead constants into existing monolith tickets | Filing micro-tickets for 8L unused regexes in `build_silver_gold_rollups.py` — duplicates `seaadd-zhtf` modularization | `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:L257-L264` |
| Orphaned `replay_diff.py` | Ticket explicit wire-or-retire decision (`seaadd-ao4v`) to `expert-silver-tools` | Blind deletion — risks discarding a tested 50M-row-safe `ddk.table_compare` release guard | `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` |
| `site/src/server/` sentinel drift | Ticket dead duplicate `readOfficeSentinels` + unused/test-only `analytics.ts` exports (`seaw5dd-1te0`) | Leaving duplicate `-88`/`-99` helpers beside live `readCounts` / `MISSING_LABEL` — invites silent drift on future fixes | `site/src/server/offices.ts:readOfficeSentinels` · `site/src/server/missing.ts:MISSING_LABEL` |

## Refactor Backlog

- **`seaadd-zhtf` (P1, `expert-silver-tools`):** `5050d1a` + `abb4c26` landed on `main`; split 2,886L `build_silver_gold_rollups.py` below 1,000L (pruning 4 dead RCV/residual regex constants at `L257-L264`) and document CLI/gates in `tools/r2_silver_intake/README.md` + `docs/context/tools.md`.
- **`seaadd-ezek` (P2, `expert-silver-tools`):** Prune 771L of verified unreachable legacy helpers across `tools/r2_silver_intake/r2_silver_intake/common.py` (346L), `io_utils.py` (321L), and 6 isolated CLI/adapter defs (104L).
- **`seaadd-ao4v` (P2, `expert-silver-tools`):** Wire `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L) into `audit_silver_outputs.py` / `publish_silver_release.py`, or retire it if superseded.
- **`seaw5dd-1te0` (P3, `expert-site`):** Prune 66L of dead/test-only code (75L with JSDoc) across `site/src/server/offices.ts:readOfficeSentinels`, `site/src/server/analytics.ts` (`STATISTICAL_COUNTY_ROLLUP_STATES`, `STATEWIDE_EAVS_ONLY_STATES`, plus retire-or-wire `EAVS_SENTINEL_LABELS`, `describeTwoGroupShift`, `formatPer100`), and `site/src/server/topic-pages.ts:NEVER`.
- **`seaadd-hcvx` (P1, coordinator — ready to close once user approves remote cleanup):** Local `main` == `origin/main` (`bbbd69b`) and `fix/pr135-polish` is pruned; only merged remote refs `origin/claude/project-thread-{7wsmvz,n2zcop}` in `dad_data` remain (0 unmerged commits).
