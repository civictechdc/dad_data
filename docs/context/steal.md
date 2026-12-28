# Steal & Bug-Twin Harvest Specialist Brief (`docs/context/steal.md`)

- **Owned paths:** `docs/context/steal.md` (repo-wide read access; routes fixes exclusively via `open` `tk` tickets to owning pods, never edits production code)
- **Last verified commit:** `e69e15d` (2026-12-28)
- **Expert pod:** `expert-steal`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md) · [tools.md](tools.md) · [site.md](site.md) · [quality-publish.md](quality-publish.md)

## Mental Model

`expert-steal` mines proven bug fixes, blind-review catches, and fail-closed guards from recent `main` commits, isolates the exact root-cause mechanism, and scans sibling pods across `dad_data`, `site/`, and `tools/` for unfixed **bug twins**.
Every candidate twin is verified directly in live code (`file:line`) and, where behavior is runtime-dependent (DataFusion SQL planning, Python decompression exceptions), proved with a bounded CPU-only micro-probe (`<= 60s`, zero production edits).
True dead ends or already-clean sibling patterns are recorded here so later waves do not re-chase them; confirmed twins are deduplicated against `.tickets/` and filed as `open` `tk` tickets routed to the owning pod with a concrete reproduction sketch and canonical flat tags.
Never edit production files or commit `.tickets/`; hand off `docs/context/steal.md` commits to `verifier-docs` after passing `audit_context_briefs.py`.

## Architecture & Key Anchors

### Wave 1 Harvested Source Commits (`HEAD` `e69e15d`)

| Source Commit | Proven Defensive Pattern Harvested | Sibling Pods Scanned | Wave 1 Result |
| --- | --- | --- | --- |
| `8fceea0` | Shared gzip/bz2 decompression catching `(OSError, EOFError, zlib.error, ValueError)` + rejecting macOS `__MACOSX/` & `._*` AppleDouble entries (`tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:_decompress_manifest_bytes`, `extract_dominion_manifest_prefix`) | `tools/r2_silver_intake/`, `tools/nc_mail_arrival/`, `read.py` | **3 confirmed twin tickets:** `sesfdd-p78l`, `sesfdd-voyu`, `sesfdd-7944` |
| `2afb6dd` / `1d7fa58` | Silver-to-Gold geo/trust/shard guards and `^ward\b` digit requirement (`tools/r2_silver_intake/r2_silver_intake/intake/adapters/enr.py:_PRECINCT_LABEL_RE`) + fail-closed defaults ([CODE_STYLE.md](../CODE_STYLE.md) §3) | `tools/r2_silver_intake/r2_silver_intake/intake/adapters/` | **1 confirmed twin ticket:** `sesfdd-lvu4` (`pdf_ocr.py` + `tabular.py`) |
| `4ff53b8` | Companion scoping, static `fileCount` parity (`site/src/static/build.ts:saveTables`), and `k < 11` / D.C. caveat visibility (`site/src/client/components/DataPanels.tsx:cardWarnings`, `CRITICAL_WARNING`) | `site/src/`, `wording.json`, `tools/nc_mail_arrival/` | **1 confirmed twin ticket:** `sesfdd-eyv3` (`DataPanels.tsx` privacy/territory drops & slot starvation) + `sesfdd-voyu` (`k >= 11` guard) |
| `4bdce27` | Replacing correlated `EXISTS` that DataFusion rejects (`sources/survey_fixed_shares.sql`, `sources/survey_low_parts.sql`) | `answers/tables/*.sql`, `sources/survey_*.sql` | **Verified clean (0 twins):** real `docspec` (DataFusion) passed all 7 remaining `EXISTS`/`NOT EXISTS` queries + `answers.py --allow-missing` exited `0` |
| `0f6ca1c` / `c25151d` | Enforcing `survey_lists` `first_year`/`last_year` bounds across all joins and inline SQL rules (`sources/survey_errata.json`) | All `sources/*.sql`, `sources/*.json`, `answers/tables/*.sql` | **Verified clean (0 twins):** all 9 SQL files + `sources/survey_errata.json` enforce both bounds |

### Verified Live Bug-Twin Seams (Wave 1 Filed Tickets)

- **`sesfdd-p78l` (`expert-silver-tools`, P1):** `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_chunked.py:_process_mixed_archive_members` (lines 3585–3598 silently drop every `.csv.gz`/`.tsv.gz` member `> 16 KiB` compressed because `gzip.decompress(head_raw)` raises `EOFError`, bypassing `except OSError:`); `_stream_cvr_zip_path` (lines 1571–1639 miss corrupt `bz2` `OSError` and truncated `bz2` `ValueError`); `_parse_cvr_file_path` (lines 1952–1972 omit `bz2`); `tools/r2_silver_intake/r2_silver_intake/intake/adapters/cvr_canonical.py:accumulate_dominion_json_cvr_into` (lines 3721–3724); `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_archives.py:_extract_wy_dem_ballots_from_tar` (lines 499–503); `tools/r2_silver_intake/r2_silver_intake/io_utils.py:decode_text_bytes` (lines 70–71).
- **`sesfdd-lvu4` (`expert-silver-tools`, P2):** `tools/r2_silver_intake/r2_silver_intake/intake/adapters/pdf_ocr.py:ocr_pdf_batch_fast_ocr` (line 864 fail-open `rec.get("complete", True)`); `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py:_CRYSTAL_PRECINCT_RE` (lines 3288–3291 match `"Ward County"`, twin of `tools/r2_silver_intake/r2_silver_intake/intake/adapters/enr.py:_PRECINCT_LABEL_RE`).
- **`sesfdd-voyu` (`expert-silver-tools`, P1, linked `sestddd-kgoc`):** `tools/nc_mail_arrival/reingest_nc_mail_dates.py:apply_k11_primary_and_complementary_suppression` (no fail-closed `threshold >= 11` check, unlike `tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` at line 1501) and `tools/nc_mail_arrival/reingest_nc_mail_dates.py:stream_nc_absentee_source` (lines 1319–1331 accept `__MACOSX/` and `._*` ZIP members).
- **`sesfdd-7944` (`expert-ingestion`, P2, linked `seicdd-w1e8`):** `read.py:files_inside` (lines 437–448, used by 22 wildcard `member` specs across `sources/survey_originals.json`, `sources/ballots_by_ranking.json`, `sources/census_block_districts.json`, `sources/polling_places_2012_2020.json`) and `read.py:read_ranked_votes` (line 591) do not exclude `__MACOSX/`, `._*` AppleDouble entries, or trailing-`/` directories.
- **`sesfdd-eyv3` (`expert-site`, P2):** `site/src/client/components/DataPanels.tsx:CRITICAL_WARNING` and `site/src/client/components/DataPanels.tsx:cardWarnings` drop `wording.json` privacy-noise (`precinct_block_weights_2024`, line 866) and territory-exclusion (`mart_8_cd_rollups_cvr_forensics`, line 686) caveats and stop at 3 warnings in input order without prioritizing privacy/suppression notices.

## Invariants & Gotchas

- **DuckDB unit tests hide DataFusion planner errors:** `tests/test_answer_tables.py` and `tests/test_odd_survey_numbers.py` execute SQL in DuckDB, while production `answers.py` runs Apache DataFusion via `docspec`. Always probe suspect SQL against real `docspec --limits limits.json job` before filing a DataFusion ticket.
- **Python `gzip` / `bz2` exception hierarchy trap:** On truncated/corrupt streams in Python 3.12, `gzip.decompress` raises `EOFError` (not an `OSError` subclass!), corrupt `bz2.decompress` raises plain `OSError` (not `gzip.BadGzipFile`), and truncated `bz2.decompress` raises `ValueError`. Catching only `OSError` or `BadGzipFile` misses live failures.
- **Zero-edit & zero-leak discipline:** `expert-steal` never edits production code, never stages `.tickets/`, and never commits literal home paths or tilde shortcuts. Point `tk` at `$HOME/Work/dad_data/.tickets` via `TICKETS_DIR` in shell env only.
- **Check `.tickets/` before filing:** Always run `tk ls` and `tk_cluster.py hygiene` against the primary ledger before creating tickets so cross-pod harvests never duplicate in-progress pod tickets (e.g., `seicdd-8b0h`, `seicdd-w1e8`, `sestddd-g3gu`, `sestddd-kgoc`).

## DI Seams & Test Surface

- **Read-only micro-probe pattern:** Use throwaway `/private/tmp` fixtures (with `TMPDIR=/private/tmp` on macOS) to verify Python decompression exceptions, `wording.json` regex coverage, or `docspec --limits limits.json job` SQL planning in `< 5s` without touching tracked files or `out/`.
- **Required specialist verification commands:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"`
  - `TICKETS_DIR="$HOME/Work/dad_data/.tickets" tk dep cycle`
- **No production test runs required for brief-only commits:** Owning pods run their full red-to-green regression suites (documented in each pod brief via [INDEX.md](INDEX.md)) when implementing routed tickets.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| DataFusion `EXISTS` sweep | Probe all 7 remaining SQL patterns directly on `docspec` and log verified-clean | Filing speculative tickets from regex grep alone — creates noise and wastes pod cycles | `answers/tables/mail_ballot_totals.sql` · `sources/survey_odd_offices.sql` |
| `survey_lists` year bounds | Verify every `.sql`/`.json` join to `survey_lists` and mark Wave 1 clean | Re-auditing already-fixed `0f6ca1c`/`c25151d` rules without new `survey_lists` consumers | `sources/survey_errata.json` · `sources/survey_ruled_out_zeros.sql` |
| Ticket granularity | Group tightly coupled sibling sites by owning pod & root mechanism (5 tickets) | One mega-ticket across 3 pods (breaks disjoint ownership) or 15 micro-tickets (backlog bloat) | [SWARM_MISSION.md](SWARM_MISSION.md) §2 · `sesfdd-p78l`..`sesfdd-eyv3` |
| Privacy caveat parity | Route `cardWarnings` regex + privacy-first slot ordering to `expert-site` | Rewriting `wording.json` to match an overly narrow UI regex — violates single-source visitor copy | `site/src/client/components/DataPanels.tsx:cardWarnings` · [TRADEOFFS.md](TRADEOFFS.md) §3 |

## Refactor Backlog

- **Wave 2 harvest targets (prune once scanned):**
  - Harvest blind-review fixes landed during Wave 1 (`seicdd-8b0h` PII normalization & SHA-256 staging, `sestddd-g3gu` oracle/trust/geo guards, `sesfdd-rdju` measure-scoped errata matching, and `survey_traded_rows.sql` DataFusion OOM fix) and scan sibling pods for unfixed twins (e.g., other `median(...)` grouped hash aggregates risking 4 GiB DataFusion spill OOM in `sources/survey_*.sql` and `answers/tables/*.sql`).
  - Audit `tools/r2_silver_intake/r2_silver_intake/intake/adapters/archive_unpacker.py` and `cli/normalize_r2_private_enclave.py` for remaining raw `gzip.decompress`/`bz2.decompress` exception twins once `sesfdd-p78l` lands its shared decompression helper.
  - Re-verify `site/src/server/topics.ts:STATE_SCOPED_COMPANIONS` and `COUNTY_SCOPED_COMPANIONS` against live published Parquet coverage on the next catalog refresh to catch newly added partial-coverage tables.
