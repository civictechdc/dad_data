# Ticket Triage Specialist Brief (`docs/context/ticket-triage.md`)

- **Owned paths:** `docs/context/ticket-triage.md` (audit-first read-only over primary `.tickets/`; mutates `.tickets/` only in explicit Execute Mode)
- **Last verified commit:** `bbbd69b` (2026-12-28)
- **Expert pod:** `expert-triage`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [SWARM_MISSION.md](SWARM_MISSION.md) · [graph-explorer.md](graph-explorer.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`expert-triage` keeps the shared `$HOME/Work/dad_data/.tickets/` backlog deduplicated, privacy-safe, contract-verified, and prioritized in plain-language User Value terms using the pure-stdlib `tk_cluster.py` CLI (`python3 -S -B`, zero network, zero ML/GPU dependencies).
Every pass runs `sync` -> `cluster` -> `seams` -> `impact` -> `hygiene` against `--repo-root "$HOME/Work/dad_data"`, caching parsed ticket metadata out-of-repo under `$HOME/.cache/dad-data-ticket-search/<repo-hash>/index.json` while re-verifying file seams on disk every run.
Duplicate and search scoring blends deterministic BM25, smoothed TF-IDF cosine similarity, and character trigram Jaccard so even tiny backlogs (`>= 2` tickets) detect near-duplicates and closed precedents cleanly.
Audit-First Mode (default) never mutates `.tickets/`: it validates claims against live files and `git log`, respects hard quarantines, and emits a concrete `tk` command plan aligned with the 9-verb workflow and 15 canonical flat tags.
Execute Mode runs only after explicit coordinator or user approval, applies edits through `tk` (`TICKETS_DIR="$HOME/Work/dad_data/.tickets"`), re-verifies `hygiene` and `tk dep cycle`, and never commits `.tickets/` into git.

## Architecture & Key Anchors

### Skill, Rubric & Pure-Stdlib CLI (`1,279`L across 4 files)

- [SKILL.md](../../.agents/skills/dad-data-ticket-triage/SKILL.md) (`71`L) — authoritative Audit-First vs. Execute Mode contract, 3 hard quarantines, 9-verb triage workflow, and ground-truth checklist.
- [triage-actions-and-user-value-rubric.md](../../.agents/skills/dad-data-ticket-triage/references/triage-actions-and-user-value-rubric.md) (`133`L) — single source of truth for the 9-verb decision matrix, canonical ticket template, `P0`–`P4` calibration, 15 canonical flat tags, and `tk` command cookbook.
- `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py` (`599`L) — standalone stdlib CLI (`__all__`: `CANONICAL_TAGS`, `Ticket`, `build_parser`, `main`, `parse_ticket_text`):
  - `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:sync_tickets` & `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:_load_cached_ticket` — incremental `(mtime_ns, size)` cache sync with automatic corrupt/malformed cache recovery and forced live seam re-verification.
  - `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:parse_ticket_text` & `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:_extract_seams` — frontmatter/heading parser plus repo-verified seam extraction (`.py`, `.ts`, `.tsx`, `.sql`, `.json`, `.jsonc`, `.toml`, `.csv`, `.yml`, `.yaml`, `.md`) and sibling `eavs_clc:<path>` / `$HOME/Work/eavs_clc/<path>` normalization.
  - `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:cmd_search` & `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:cmd_cluster` — BM25 + field recall + trigram search; smoothed TF-IDF + trigram duplicate clustering (`--threshold`, `--closed-threshold`) and closed-precedent matching.
  - `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:cmd_seams` & `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:cmd_impact` — open file-seam hotspot ranking, transitive dep/dependent traversal, highest open dependent priority, and `CROSS_POD_RULES` boundary alerts (`site <-> wait_time_poller`, `dad_data <-> eavs_clc`).
  - `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:cmd_hygiene` — audits open tickets for `missing_tags`, `non_canonical_tags` (`CANONICAL_TAGS`), `missing_priority`, `missing_acceptance`, `broken_file_ref`, `home_path_leak` (`_LEAK_PATS`), transitive `P0`/`P1` `priority_inversion`, and `eavs_fork_pin_reminder` (`FORK_PIN_PREFIXES`).
- `.agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py:TkClusterTest` (`476`L) — 13 pure-stdlib `unittest` cases covering empty/missing `.tickets/`, cache recovery, ranking, clustering, seams, cross-pod impact, path traversal/symlink escape rejection, `--semantic` removal, and planted negative controls.

### Live Backlog Baseline (`bbbd69b`)

- **Post-Wave-1 shape (55 total):** `47` open (`40` `open`, `7` `in_progress`; `1` P0, `22` P1, `20` P2, `4` P3), `8` closed (`5` Wave 1 completions + `3` Wave 2 exact-duplicate merges: `seicdd-kx4a` -> `seeufdd-v8sa`, `seicdd-zfqq` -> `seeufdd-ryit`, `seicdd-ud78` -> `seeufdd-9nd1`/`seeufdd-zuxy`/`seeufdd-k5bb`).
- **Hygiene & graph gate:** `0` violations (`tk_cluster.py hygiene`, repaired from `17` across 8 open tickets), `0` dependency cycles (`tk dep cycle`), `6` `eavs_fork_pin_reminder` notices, `25` quarantined open tickets preserved untouched in status/priority, and `1` `>= 0.35` similarity pair (`seeufdd-9nd1` vs. `seeufdd-zuxy`, `0.471` — verified non-duplicate sibling DocSpec functions).
- **Top P0/P1 seam hotspots (coordination bottlenecks):**
  - `limits.json` (`6`: P0 `in_progress` `seqpedd-6fnn` + 5 `eavs-migration` P1s `seeufdd-9nd1`, `seeufdd-k5bb`, `seeufdd-ryit`, `seeufdd-v8sa`, `seeufdd-zuxy`).
  - `tests/test_answer_tables.py` (`6`) & `tests/test_answers.py` (`4`) — 3-rule answer SQL & `eavs` asset migration (`sea7dd-7h8h`, `sea7dd-8zsh`, `sea7dd-9y34`, `seeufdd-159w`, `seeufdd-zuxy`, `sege0dd-0b4r`).
  - `eavs_clc:eavs/fips.py` (`4`) & `eavs_clc:eavs/io.py` (`3`) — native DDK function ports (`seeufdd-9nd1`, `seeufdd-ryit`, `seeufdd-v8sa`, `seeufdd-zuxy`).
  - `answers.ddk.json` (`3`), `answers.py` (`3`), `answers/assets/corrections.csv` (`3`), `answers/assets/upstream_errata.csv` (`3`) — errata/corrections & catalog migration (`sea7dd-8zsh`, `sea7dd-9y34`, `seeufdd-159w`, `seeufdd-k5bb`, `sege0dd-0b4r`, `sege0dd-il74`, `sej3dd-itpt`).
  - `site/package.json` (`3`), `site/src/server/search.ts` (`2` `in_progress`: `sej3dd-ewv4`, `sesfdd-mp48`), `site/src/server/data-service.ts` (`2` P1; `5` all-priority).
  - `publish.py` & `tests/test_publish.py` (`2` P1: `seqpedd-k0bv`, `seqpedd-lxt7`; `6`/`5` all-priority).
  - `tools/nc_mail_arrival/reingest_nc_mail_dates.py` (`2` P1 `in_progress` privacy: `sesfdd-voyu`, `sestddd-kgoc`) and `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_archives.py`, `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_chunked.py`, `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_silver.py` (`2` P1 each: `sesfdd-p78l`, `sestddd-fthg`).

## Invariants & Gotchas

- **Share-worktree targeting:** Default `--repo-root` is `Path.cwd()`, which points to an isolated `share` worktree rather than the shared primary ledger. Always pass `--repo-root "$HOME/Work/dad_data"` to `tk_cluster.py` and `TICKETS_DIR="$HOME/Work/dad_data/.tickets"` to `tk`; never stage or commit `.tickets/`.
- **Audit-First & 3 hard quarantines:** Never mutate `.tickets/` outside explicit Execute Mode, and never downgrade or close (1) `in_progress` tickets backed by active worktrees/rehearsals, (2) `privacy` / `survey-quality` tickets without linked regression test proof, or (3) `eavs-upstream` tickets until the upstream `civictechdc/eavs_clc` PR is merged or superseded with evidence. Note: `cmd_hygiene` does not enforce quarantines automatically.
- **Unittest path gotcha:** Running `python3 -S -B -m unittest .agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py` fails with `ValueError: Empty module name` because `unittest` converts the leading `.agents` dot into an empty package name. Use `unittest discover` (below) or invoke the script file directly.
- **Stale cache vs. live filesystem:** `_load_cached_ticket` re-runs `_extract_seams` on every sync even on cache hits so newly created or deleted repo files immediately update `seams` and `broken_file_ref` (`test_stale_seam_cache_reverified_on_sync`).
- **Path-traversal & symlink containment:** `_extract_seams` drops `..` segments and symlinks resolving outside `--repo-root` (`test_path_traversal_and_symlink_escape_rejected`).
- **Scope limits of `cmd_hygiene`:** `cmd_hygiene` scans only `status != "closed"` tickets, does not check dependency cycles (run `tk dep cycle` separately in Execute Mode), coerces unknown `status` strings to `"open"` in `parse_ticket_text`, and uses case-sensitive `_LEAK_PATS` (unlike case-insensitive `.agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py:_LEAK_PATTERNS`).
- **Path-ref authoring rule:** Always write repo-relative paths (not bare filenames like `index.ts` or `schema_probe.py`), qualify remote R2 keys as full URLs (e.g., `https://dad.spicygov.ai/ddk-catalogs/eavs-clc/current.json`), and avoid fake non-existent `.py`/`.ts`/`.csv` paths for planned-new files so `_extract_seams` records real seams with zero `broken_file_ref` noise.
- **`graph-insights` intake rule:** Every open `graph-insights` ticket from `expert-graph-explorer` must carry a reproducible witness query, keep the `"Unusual, not proven wrong"` uncertainty label until primary-filing verification, and route edits to the owning domain pod.

## DI Seams & Test Surface

- **CLI injection seams:** `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:main(argv)` accepts `--repo-root`, `--cache-dir`, and `--json`, letting `.agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py:_run_cli` test full CLI runs in isolated `tempfile.TemporaryDirectory` repos with zero shared-cache or working-tree side effects.
- **Unit suite (13 tests, pure stdlib, `<1`s):**
  - `python3 -S -B -m unittest discover -s .agents/skills/dad-data-ticket-triage/scripts -p 'test_*.py' -v`
- **Live audit-first triage sweep (read-only on primary `.tickets/`):**
  - `SCRIPT=.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py`
  - `python3 -S -B "$SCRIPT" sync --repo-root "$HOME/Work/dad_data" --json`
  - `python3 -S -B "$SCRIPT" cluster --repo-root "$HOME/Work/dad_data" --threshold 0.35 --json`
  - `python3 -S -B "$SCRIPT" seams --repo-root "$HOME/Work/dad_data" --min-tickets 2 --json`
  - `python3 -S -B "$SCRIPT" hygiene --repo-root "$HOME/Work/dad_data" --json`
  - `python3 -S -B "$SCRIPT" impact <ticket-id> --repo-root "$HOME/Work/dad_data" --json`
- **Context brief gate:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Scoring engine | Pure-stdlib BM25 + smoothed TF-IDF + char trigram Jaccard (`python3 -S -B`) | Optional `--semantic` embedding / GPU / LanceDB backend — adds env drift, lockfile weight, and non-determinism | `.agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py:test_semantic_flag_removed` · `.agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py:test_two_ticket_near_duplicate_tfidf_smoothing` |
| Cache location | Out-of-repo `$HOME/.cache/dad-data-ticket-search/<repo-hash>/index.json` | Storing cache under `.tickets/` or repo root — risks accidental git commits and dirty worktrees across pods | `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:sync_tickets` |
| Mutation safety | Audit-First read-only default; Execute Mode only on explicit approval | Auto-mutating `.tickets/` during exploratory sweeps — risks clobbering active `in_progress` slices or quarantined items | [SKILL.md](../../.agents/skills/dad-data-ticket-triage/SKILL.md) |
| Tag vocabulary | 15 flat kebab-case tags in `CANONICAL_TAGS` | Colon-faceted or ad-hoc ML/GPU tags — fragments `tk ls -T` filters and breaks pod routing | `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:CANONICAL_TAGS` |
| Seam freshness | Re-run `_extract_seams` on disk even for mtime/size cache hits | Trusting cached `seams`/`broken_paths` blindly — misses file moves/deletions made after a ticket was written | `.agents/skills/dad-data-ticket-triage/scripts/test_tk_cluster.py:test_stale_seam_cache_reverified_on_sync` |

## Refactor Backlog

- **Cross-pod asset seam rule:** Add `answers/assets/` <-> `site/` to `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:CROSS_POD_RULES` (with a matching negative-control test) so `impact` alerts on the curated CSV copy seam documented in [TRADEOFFS.md](TRADEOFFS.md) §3.
- **Complete `eavs_clc` migration reminders:** Expand `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:FORK_PIN_PREFIXES` beyond `functions/` and `pyproject.toml` to cover `tools/survey_error_evidence/` (`moved_rows.csv`) and `tools/wait_time_poller/README.md` (`wait_times_ingest.py`) where `eavs_clc` migration refs live.
- **Case-insensitive leak parity:** Match `re.IGNORECASE` from `.agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py:_LEAK_PATTERNS` inside `.agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py:_LEAK_PATS` so lowercase personal path leaks fail `cmd_hygiene` too.
- **Unknown-status hygiene flag:** Surface non-standard frontmatter `status` values in `cmd_hygiene` instead of silently coercing them to `"open"` inside `parse_ticket_text`, preventing silent misrouting of typos like `in-progress`.
