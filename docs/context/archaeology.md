# Branch, Worktree & Dead-Code Archaeology Brief (`docs/context/archaeology.md`)

- **Owned paths:** `docs/context/archaeology.md` (read-only forensics over git refs, worktrees, and orphan/dead-code surfaces; routes fixes via `open` `tk` tickets)
- **Last verified commit:** `4e3222c` (2026-12-28)
- **Expert pod:** `expert-archaeologist`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [SWARM_MISSION.md](SWARM_MISSION.md) · [tools.md](tools.md) · [site.md](site.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`expert-archaeologist` maps every branch, worktree, stash, and unreferenced code surface in `dad_data` (and cross-repo branch hazards in sibling `$HOME/Work/eavs_clc`) before anyone prunes, merges, or rewrites history.
Each ref is classified into one of three buckets: **(a)** already merged/superseded on `main` (0 unmerged commits), **(b)** active unmerged work, dirty sister worktree, or cross-repo salvage hazard with exact SHAs and paths, or **(c)** active swarm `share` worktree (**hands off**).
Static AST and import-graph sweeps check root Python, `functions/`, `shared/`, `sources/`, `answers/`, `site/`, and `tools/` for orphaned files, dark tests, and transitively unreachable or test-only helpers.
Every confirmed high-signal dead-code or salvage finding is filed as an `open` `tk` ticket routed to the owning pod.
This specialist never deletes worktrees, never runs `git branch -D`, never mutates foreign branches or dirty user files, and never commits `.tickets/` or local user paths.

## Architecture & Key Anchors

### Branch & Worktree Inventory (`HEAD` `4e3222c`, 17 worktrees, 0 stashes, 0 tags)

| Ref / Worktree | Tip SHA | Status vs `main` (`4e3222c`) | Dirty State | Class & Action |
| --- | --- | --- | --- | --- |
| `main` (`$HOME/Work/dad_data`) | `4e3222c` | Exact match to `origin/main` & `refs/remotes/local-main` (`0` ahead / `0` behind) | Clean tracked; untracked `.tickets/` | Reconciled through Wave 3; **0 local `git branch -d` candidates** |
| `feat/b5-dad-council` (`<tmp-wt>/wt-b5-dad-council`) | `4d9c900` | **4 ahead, 22 behind** `main` (72 files, +2,975/-1,236) | **Dirty:** 5 modified + 4 untracked `answers/` files | **(b) Active sister branch — hands off!** Do not touch or prune |
| `feat/dad-waittimes-and-essay-mount` (`<tmp-wt>/wt-dad-waittimes-mount`) | `0913898` | **0 ahead, 17 behind** `main` (ancestor of `4e3222c`) | **Dirty:** 18 modified + 5 untracked `site/` & `tools/` files | **(b) Dirty active sister worktree — DO NOT prune!** Even though tip `0913898` is merged, uncommitted essay/wait-times mount work lives here |
| `origin/claude/project-thread-7wsmvz` | `49a67f4` | **3 ahead, 15 behind** `main` (base `72d4728`: `7229da8`, `d5a10f6`, `49a67f4`) | Remote ref | **(b) Active unmerged salvage — DO NOT prune!** Survey low-office rule, 24 settled numbers, `survey.yml` push trigger (`seaw5dd-41wx`; `seaadd-hcvx` no longer safe to delete this ref) |
| `origin/claude/project-thread-n2zcop` | `53b8efe` | **0 ahead, 268 behind** `main` (ancestor) | Remote ref | **(a) Sole safe remote prune candidate in `dad_data`** (0 unmerged); **never** prune identically named `eavs_clc` ref |
| 14 active `swarm-*-dad-data` worktrees | `4e3222c`+ | All 14 Wave 4 `share` worktrees (incl. `expert-harvester`) | Active workers | **(c) Active swarm worktrees — hands off!** |

### Cross-Repo Branch Hazard (`$HOME/Work/eavs_clc`, `main` `7150dac`)

- **DO NOT prune `eavs_clc`'s `origin/claude/project-thread-n2zcop` (`76fff60`, 15 ahead / 8 behind `7150dac`) until `seeufdd-so92` lands:** `eavs_clc` `76fff60` remains the **sole surviving ref** holding `eavs_clc/eavs/assets/moved_rows.csv` (3,813L, SHA-256 `2b8a8c5633d2270d72d37e06deae1f0a9fad692c9d6b9133aaa332edbe354a7d`), absent from both `7150dac` and `652605c` and required by `tools/survey_error_evidence/README.md` (`L12`) and `tools/survey_error_evidence/evidence.py:moved_rows` (`L465`, `L568`).
- Two other unmerged 1-commit prototypes remain on `eavs_clc` remotes: `origin/claude/project-thread-doqm01` (`f924b29`, 1 ahead / 241 behind) and `origin/claude/project-thread-k3fp9z` (`bd0b605`, 1 ahead / 125 behind).

### Verified Dead-Code & Orphan-Script Anchors (`4e3222c`)

- **`r2_silver_intake` Wave 1/2 dead code (freshness re-verified at `4e3222c`, `seaadd-ezek` & `seaadd-ao4v` still valid):**
  - `tools/r2_silver_intake/r2_silver_intake/common.py:L179-L993` (993L) — 346L dead across 11 legacy connector defs (`CompanionPaths`, `paths_for`, `assert_tier_a_url_safe`, `project_allowlist_columns`, `_validate_downloaded_bytes`, `fetch_with_content_guard`, `fetch_socrata_paginated`, `fetch_arcgis_paginated`, `load_env_key`, `normalize_state_abbr`, `normalize_county_fips`).
  - `tools/r2_silver_intake/r2_silver_intake/io_utils.py:L261-L657` (703L, shifted +7L in Wave 3) — 321L dead across 13 legacy helpers (`find_zip_member`, `coerce_arrow_int`, `normalize_year_state_keys`, `clean_opt_str_scalar`, `clean_opt_str`, `nonneg_float`, `col_nonneg`, `extract_value`, `safe_rate`, `parse_nonneg_int`, `is_exact_int_array`, `parse_acs_b29001_dat`, `federal_general_election_day`).
  - Six isolated dead helpers (104L total): `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:fetch_json_url` (`L344-L378`, file 894L), `tools/r2_silver_intake/r2_silver_intake/cli/audit_silver_outputs.py:_audit_parquet_receipt` (`L935-L982`), `tools/r2_silver_intake/r2_silver_intake/cli/promote_h1_ring0.py:_extract_parquet_source_keys` (`L303-L306`), `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:_load_dominion_event_metadata` (`L3711-L3720`, shifted +18L) & `open_text_lines_from_bytes` (`L4736-L4738`, shifted +8L), and `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py:_normalize_excel_sheet_df` (`L1240-L1243`).
  - `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L, `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:ReplayDiffResult`) — still test-only (`tools/r2_silver_intake/tests/test_canary_conservation.py`), zero CLI callers or README entries (`seaadd-ao4v`).
  - `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py` shrank to 2,694L via `tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py` (456L, 0 dead symbols), but still keeps the 4 dead RCV/residual regex constants at `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:L269-L276` (8L) and remains undocumented in `tools/r2_silver_intake/README.md` (`seaadd-zhtf`, `in_progress`). Minor Wave 3 unused utilities: `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:is_gzip_bytes` (`L28-L30`) & `is_bz2_bytes` (`L33-L35`, 6L total), and test-only `tools/r2_silver_intake/r2_silver_intake/intake/json_pii_scan.py:detect_recursive_json_pii_keys` (`L119-L133`, 15L).
- **`site/src/` Wave 4 audit (`155` files under `site/src/`, `139` TS/TSX/CSS, `14` `site/src/data/`, `4` `site/public/`, `30/30` test/E2E files wired in `site/package.json`):**
  - `seaw5dd-1te0` freshness update: `site/src/server/analytics.ts:EAVS_SENTINEL_LABELS` (`L79-L84`) is now **live** in `site/src/client/pages/StatePage.tsx:L16` & `L120-L122` (Wave 3 `bbc1b89`). Remaining confirmed dead/test-only targets (60L): zero-ref `site/src/server/offices.ts:readOfficeSentinels` (`L166-L178`), `site/src/server/analytics.ts:STATISTICAL_COUNTY_ROLLUP_STATES` (`L4`), `STATEWIDE_EAVS_ONLY_STATES` (`L8`), `site/src/server/topic-pages.ts:NEVER` (`L98`), plus test-only `site/src/server/analytics.ts:describeTwoGroupShift` (`L413-L439`) & `formatPer100` (`L479-L495`).
  - **Staged Phase-2 UI modules (test-only on `main`, actively mounted in sister worktree — NOT dead):** `site/src/client/components/MailVoterRollEssay.tsx` (534L), `site/src/server/k11-suppression.ts` (302L), `site/src/server/mail-essay-act1.ts` (339L), `site/src/server/mail-roll-essay.ts` (50L), and `site/src/server/voter-roll-essay-act2.ts` (338L) have 0 production callers on `4e3222c` (`dd-nw0l`), as do `site/src/client/components/CountyPressKit.tsx:VendorLedger` (182L), `site/src/server/county-press-kit.ts:buildGrantEntityLinks`, `buildCourtCaseUrl`, and `VENDOR_LEDGER_EXCEPTION_PILL` (`dd-fiqc`); the essay mount is in progress on dirty sister worktree `feat/dad-waittimes-and-essay-mount`.
- **Confirmed clean (zero dead symbols):** Wave 3 modules `publish_gates.py` (119L), `publish.py` (945L), `functions/_eavs_core/{coverage,fips_helpers,io_helpers,sentinels}.py`, `functions/{eric_membership,notice_reason_shares,precinct_towns}/rules.py`, `tools/nc_mail_arrival/{suppression,zip_filters}.py`, `site/src/server/ddk-search-client.ts` (904L, live via `site/src/server/api-routes.ts`), `site/src/server/search-index.ts` (81L), and `site/src/server/table-corrections-meta.ts` (207L). Zero dark Python or TS test files repo-wide.

## Invariants & Gotchas

- **Read-only on foreign state:** Never run `git branch -D`, `git worktree remove`, `git reset`, or `git clean` on sister branches (`feat/b5-dad-council`, `feat/dad-waittimes-and-essay-mount`) or active `swarm-*-dad-data` worktrees.
- **Merged tip ≠ safe-to-prune worktree:** `feat/dad-waittimes-and-essay-mount` tip `0913898` is an ancestor of `4e3222c`, **but** its worktree holds 23 uncommitted modified/untracked files. Always check `git -C <wt> status -sb` before classifying any worktree safe to remove.
- **Re-check remote thread branches every wave:** `origin/claude/project-thread-7wsmvz` had 0 unmerged commits at Wave 2 (`77f30bb`), then received 3 new commits (`7229da8`, `d5a10f6`, `49a67f4`) on top of `72d4728`. Never assume a previously merged remote branch stayed frozen.
- **Same thread branch name ≠ same merge status across repos:** `dad_data`'s `origin/claude/project-thread-n2zcop` (`53b8efe`) is merged, whereas `eavs_clc`'s `origin/claude/project-thread-n2zcop` (`76fff60`) holds the sole copy of `moved_rows.csv` (`seeufdd-so92`).
- **Check Vite aliases & staged sister mounts before declaring dead code:** `site/vite.config.ts` aliases `site/src/static/sources.ts`; `MailVoterRollEssay` (`dd-nw0l`) and `VendorLedger` (`dd-fiqc`) are intentionally staged for sister-branch mounting, not dead code.
- **Zero path or `.tickets/` leaks:** Redact temp worktree paths as `<tmp-wt>/...`; never commit literal local home paths, tilde-home shortcuts, or `.tickets/`.

## DI Seams & Test Surface

- **Read-only git forensics commands (both repos):**
  - `git worktree list && git branch -a -vv && git stash list`
  - `git rev-list --left-right --count main...origin/claude/project-thread-7wsmvz`
  - `git -C "$HOME/Work/eavs_clc" rev-list --left-right --count 7150dac...origin/claude/project-thread-n2zcop`
- **Brief & ticket hygiene verification:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py --repo-root "$HOME/Work/dad_data" hygiene`
- **Owning-pod verification after dead-code cleanup:**
  - `cd site && npm run typecheck && npm run test:unit` (`seaw5dd-1te0`)
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked ruff check . && uv run --directory tools/r2_silver_intake --locked ruff format --check . && EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest` (`seaadd-zhtf`, `seaadd-ezek`, `seaadd-ao4v`)

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Dirty merged sister worktree | Keep `feat/dad-waittimes-and-essay-mount` protected despite `0913898` ancestor status | Pruning based on `git branch --merged` alone — would destroy 23 uncommitted essay/wait-times files | `dd-nw0l` · `dd-fiqc` |
| Re-activated `7wsmvz` remote | File salvage ticket `seaw5dd-41wx` (`expert-quality-pub-w2` + `expert-devops-infra`) and block pruning under `seaadd-hcvx` | Blindly pruning `origin/claude/project-thread-7wsmvz` from Wave 2 notes — would drop `7229da8..49a67f4` | `sources/survey_usual_numbers.sql` · `.github/workflows/survey.yml` |
| Staged Phase-2 UI modules | Classify `MailVoterRollEssay` + `VendorLedger` as staged under `dd-nw0l`/`dd-fiqc`, not dead | Filing duplicate dead-code removal tickets — conflicts with active sister worktree mount | `site/src/client/components/MailVoterRollEssay.tsx` · `site/src/client/components/CountyPressKit.tsx:VendorLedger` |
| Cross-repo thread-branch pruning | Verify per-repo ancestry; protect `eavs_clc` `76fff60` until `seeufdd-so92` vendors `moved_rows.csv` | Bulk-deleting `origin/claude/project-thread-n2zcop` across repos — orphans `tools/survey_error_evidence/evidence.py:moved_rows` | [eavs-upstream.md](eavs-upstream.md) · `seeufdd-so92` |

## Refactor Backlog

- **`seaadd-hcvx` (P1, coordinator — scope narrowed):** Local `main` == `origin/main` (`4e3222c`) and `fix/pr135-polish` is pruned; **only `origin/claude/project-thread-n2zcop` (`53b8efe`)** in `dad_data` is safe to remote-prune (0 safe local `git branch -d` candidates exist because both `feat/*` worktrees are dirty). `origin/claude/project-thread-7wsmvz` (`49a67f4`) now has 3 unmerged commits tracked separately for salvage.
- **`seaw5dd-41wx` (P2, `expert-quality-pub-w2` + `expert-devops-infra`):** Evaluate/salvage `7229da8`, `d5a10f6`, and `49a67f4` from `origin/claude/project-thread-7wsmvz` (linked to `seaadd-hcvx`).
- **`seaadd-zhtf` (P1, `expert-silver-tools`, `in_progress`):** Split remaining 2,694L `build_silver_gold_rollups.py` below 1,000L, prune 4 dead regex constants at `L269-L276`, and document CLI/gates in `tools/r2_silver_intake/README.md` + `docs/context/tools.md`.
- **`seaadd-ezek` (P2, `expert-silver-tools`):** Prune 771L of verified unreachable legacy helpers across `common.py` (346L), `io_utils.py` (321L, now `L261-L657`), and 6 isolated CLI/adapter defs (104L; `cvr_canonical.py` shifted to `L3711-L3720` & `L4736-L4738`), plus optionally 6L unused `compression_utils.py:{is_gzip_bytes,is_bz2_bytes}`.
- **`seaadd-ao4v` (P2, `expert-silver-tools`):** Wire `tools/r2_silver_intake/r2_silver_intake/intake/replay_diff.py:compare_silver_tables` (594L) into `audit_silver_outputs.py` / `publish_silver_release.py`, or retire it if superseded.
- **`seaw5dd-1te0` (P3, `expert-site`):** Prune 60L of remaining dead/test-only helpers (`site/src/server/offices.ts:readOfficeSentinels`, `site/src/server/analytics.ts` [`STATISTICAL_COUNTY_ROLLUP_STATES`, `STATEWIDE_EAVS_ONLY_STATES`, `describeTwoGroupShift`, `formatPer100`], `site/src/server/topic-pages.ts:NEVER`); drop `EAVS_SENTINEL_LABELS` (now live in `site/src/client/pages/StatePage.tsx:L16`).
