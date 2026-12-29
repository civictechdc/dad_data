# Steal & Bug-Twin Harvest Specialist Brief (`docs/context/steal.md`)

- **Owned paths:** `docs/context/steal.md` (repo-wide read access; routes fixes exclusively via `open` `tk` tickets to owning pods, never edits production code)
- **Last verified commit:** `4e3222c` (2026-12-28)
- **Expert pod:** `expert-steal`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md) · [tools.md](tools.md) · [site.md](site.md) · [quality-publish.md](quality-publish.md) · [devops-infra.md](devops-infra.md)

## Mental Model

`expert-steal` mines proven bug fixes, blind-review catches, and fail-closed guards from recent `main` commits, isolates the exact root-cause mechanism, and scans sibling pods across `dad_data`, `site/`, and `tools/` for unfixed **bug twins**.
Every candidate twin is verified directly in live code (`file:line`) and, where behavior is runtime-dependent (DataFusion `FairSpillPool` SQL planning, DuckDB suppression math, Python exception/NaN/regex/XML/JSON parsing), proved with a bounded CPU-only micro-probe (`<= 60s`, zero production edits).
Already-clean siblings and already-tracked items are recorded here so later waves do not re-chase them; confirmed twins are deduplicated against `.tickets/` via `tk_cluster.py search` and filed as `open` `tk` tickets routed to the owning pod with canonical flat tags and zero hygiene violations.
Never edit production files or commit `.tickets/`; hand off `docs/context/steal.md` commits to `verifier-docs` after passing `audit_context_briefs.py`.

## Architecture & Key Anchors

### Wave 4 Harvested Source Commits (`HEAD` `4e3222c`, Wave 3 range `2054293..4e3222c`)

| Source Commit | Proven Defensive Pattern Harvested | Sibling Pods Scanned | Wave 4 Result |
| --- | --- | --- | --- |
| `a0fea22` / `d865729` (`sesw4dd-u6sd`, `sestddd-kgoc`) | Multi-row `k < 11` residual slack, zero-value decoy complement trap, `min_k >= 11` & non-bool/finite-int count guards (`tools/r2_silver_intake/r2_silver_intake/cli/silver_gold_rollup_guards.py`, `456L`) | `answers/tables/`, `tools/voter_panel_partner_kit/`, `tools/nc_mail_arrival/` | **2 confirmed P1 privacy tickets:** `sesw4dd-yyb7` (`answers/tables/voter_roll_churn.sql`, since fixed) and `sesw4dd-3ry1` (`tools/voter_panel_partner_kit/export_partner_churn.py`, `tools/nc_mail_arrival/suppression.py`, `tools/nc_mail_arrival/zip_filters.py`); `tools/nc_mail_arrival/suppression.py` multi-row sub-count slack & zero-sibling already hardened in Wave 3 |
| `9894e5d` / `d865729` (`sesw4dd-f9g3`, `sesfdd-p78l`) | Exhaustive recursive JSON PII scanning (`tools/r2_silver_intake/r2_silver_intake/intake/json_pii_scan.py`, `196L`), bounded `256 MiB` decompression (`tools/r2_silver_intake/r2_silver_intake/compression_utils.py`, `123L`), `\A...\Z` + `.fullmatch()` | `read.py`, `tools/r2_silver_intake/`, `tools/voter_panel_partner_kit/` | **1 confirmed P1 privacy ticket:** `sesw4dd-3ldj` (`read.py` XML attributes, `>16`-depth JSON, CVR headers, `jsonapi_rows`/`read_ranked_votes` null crashes); Wave 4 note appended to existing `sedi8dd-zg6q` for remaining raw `gzip`/`bz2` calls in `tools/r2_silver_intake/r2_silver_intake/intake/adapters/archive_unpacker.py` & `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_private_enclave.py` |
| `d8cb399` / `ffdb4c0` (`publish_gates.py`, `119L`) | `unchecked_survey` staleness, `expected_changes` scoping, and DI-clean release gate checks | `publish.py`, `answers.py`, `answers/tables/` | No unfixed publish-gate twins in `publish_gates.py`; `answers.py:131,253` explicit-`null` dict accesses kept in Refactor Backlog |
| `2b71e31` / `4e3222c` (`sea7dd-7h8h`) | Wrong-row / coverage / error guards, sub-county `office_errors` vs `county_errors` scoping, blocking `district_rates` fallback resurrection | All `answers/tables/*.sql` (`mart_*`, `county_*`, `office_errors`, `in_person_voters`, `row_number()` tables) | **1 confirmed P1 survey-quality ticket:** `sesw4dd-osni` (`answers/tables/mart_9_vcu_jurisdictions.sql` + `answers/tables/in_person_voters.sql` `few_answered` audit); `answers/tables/county_errors.sql` has `0` sub-county pollworker/mail errata; `row_number() ... choice = 1` source-priority tables verified clean of fallback resurrection |

### Verified Live Bug-Twin Tickets (Open / In-Progress at `4e3222c`)

- **Wave 4 newly filed (`4e3222c`):**
  - **`sesw4dd-yyb7` (`expert-answers`, P1, `privacy, answers`, linked `sesw4dd-u6sd`, `sestddd-kgoc`):** fixed. `answers/tables/voter_roll_churn.sql` hid another race only on `primary_suppressed_count = 1` (`HISPANIC=50/3 + ASIAN=50/4` alongside `WHITE=500/50`, `BLACK=400/50`, `ALL=1000/107` left `7 < 11`, slack `6`), and could pick a race that nobody left as the decoy (`OTHER=20/0` left exactly `3 < 11`). It now drops both gaps unless `functions/enough_left_over/function.json` allows what is left over, both of voters who left and of voters who stayed. `tests/test_voter_roll_churn.py` plants both cases.
  - **`sesw4dd-osni` (`expert-answers`, P1, `answers, survey-quality`, linked `segewfdd-3e9z`):** `answers/tables/mart_9_vcu_jurisdictions.sql:55-56,73-80` joins `answers/tables/state_errors.sql` and `answers/tables/office_errors.sql` yet omits `turnout_error`, `mail_swap`, `zero_mail_rejections`, `zero_removals`, `pollworker_swap`, and `zero_pollworkers` rate guards (leaving statewide `MA`/`VT`/`WI`/`MI` and unrepaired town errata published); also audits `answers/tables/in_person_voters.sql` `few_answered` 90% coverage parity.
  - **`sesw4dd-3ry1` (`expert-silver-tools`, P1, `privacy, tools`, linked `sestddd-kgoc`, `sesw4dd-u6sd`):** `tools/voter_panel_partner_kit/export_partner_churn.py:48-52,861` (`2,363L` god-file — carve sibling validator) enforces only `min_k < 2`, accepts `bool`/`NaN`/`Inf` counts (`NaN` skips suppression), and uses `^...$` + `.match()` (accepting trailing `\n`); `tools/nc_mail_arrival/suppression.py:454-465` (`678L`) misses two-sided `k < 11` parent-complement leaks (`sent=100/returned=96`, `accepted=96/cured=93`, `returned=100/arrived_post_eday=95`, `share_arrived_by_t*`); `tools/nc_mail_arrival/zip_filters.py:11-35` (`35L`) accepts `'../escape.csv'` and `'/abs/path.csv'`.
  - **`sesw4dd-3ldj` (`expert-ingestion`, P1, `privacy, ingestion`, linked `seicdd-w1e8`, `sesfdd-7944`):** `read.py` (`1,528L` god-file) misses XML attribute PII in `read_xml` (L809–820), truncates JSON PII scanning at depth `16` in `_observed_keys` (L787–806), misses trailing CVR headers after `'Ballot Style'` in `read_cast_choices` (L555) and row-2 contest headers in `read_cast_votes` (L506), crashes on `'Marks': null` in `read_ranked_votes` (L594–605), and crashes 5/5 on spec-valid null/string JSON:API nodes in `jsonapi_rows` (L224–238, used by `sources/eac_voting_systems.json` & `sources/eac_testing_labs.json`).
  - **Existing ticket note (`sedi8dd-zg6q`):** recorded remaining raw unbounded `gzip.decompress`/`bz2.decompress` calls in `tools/r2_silver_intake/r2_silver_intake/intake/adapters/archive_unpacker.py` (L1240, 1314, 1334, 1765, 2200, 4106, 4422) and `tools/r2_silver_intake/r2_silver_intake/cli/normalize_r2_private_enclave.py` (L1340, 2302, 2539–2601) bypassing `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:decompress_member_bytes`.
- **Carryover open/in-progress twins (Wave 1–2):** `sesw4dd-9csc` (`in_progress`, `expert-quality-publish`, P1, `sources/survey_odd_offices.sql` / `sources/survey_proven_totals.sql` / `sources/survey_broken_lists.sql` DataFusion `FairSpillPool` OOM), `sesw4dd-iqwt` (`in_progress`, `expert-site`, P2, `site/src/server/errata-match.ts` & `site/src/server/analytics.ts` `\b` misses), `sesfdd-7944` (`in_progress`, `expert-ingestion`, P2, `read.py` wildcard ZIP AppleDouble + backslash), `sesfdd-lvu4` (`open`, `expert-silver-tools`, P2, `tools/r2_silver_intake/r2_silver_intake/intake/adapters/pdf_ocr.py:864` & `tools/r2_silver_intake/r2_silver_intake/intake/adapters/tabular.py`), `sesfdd-eyv3` (`open`, `expert-site`, P2, `site/src/client/components/DataPanels.tsx:cardWarnings`). Closed in Wave 3: `sesw4dd-u6sd`, `sesw4dd-f9g3`, `sesfdd-p78l`, `sesfdd-voyu`, `sestddd-kgoc`.

## Invariants & Gotchas

- **Multi-row, zero-decoy, and two-sided `k < 11` traps:** Checking `primary_suppressed_count == 1` misses `>= 2` suppressed rows whose residual slack `residual - (|S| - 1) < 11`; sorting complements by `removed ASC` picks `removed = 0` decoys that add zero masking; one-sided `1 <= child < 11` misses two-sided parent complements (`0 < parent - child < 11`) and implied `share * denom` counts.
- **DuckDB unit tests hide DataFusion planner & spill errors:** `tests/test_answer_tables.py` and `tests/test_odd_survey_numbers.py` run DuckDB, while production `survey.yml` and `answers.py` run DataFusion via `docspec`. Always probe suspect SQL against real `docspec --limits limits.json job` and inspect `[docspec-metric]` `pool_reserved_peak` and `joins[].build_rows`.
- **Input-type, depth, XML-attribute & regex traps:** Python `isinstance(True, int)` is `True` and `float("nan") < 11` is `False` (silently skipping suppression!); depth-capped JSON scans (`max_depth=16`) fail open on deeply nested payloads; `xml.etree` child-tag iteration ignores `elem.attrib`; `_` is a `\w` char (breaking `\b` on underscore IDs); `^...$` with `.match()` accepts trailing `\n` (use `\A...\Z` with `.fullmatch()`).
- **JSON `null` & decompression bounds:** Explicit JSON `{"k": null}` causes `d.get("k", {})` to return `None` (write `(d.get("k") or {})`); raw `gzip.decompress`/`bz2.decompress` bypasses `tools/r2_silver_intake/r2_silver_intake/compression_utils.py` `256 MiB` limits and `CorruptCompressedStreamError`.
- **Zero-edit & zero-leak discipline:** Never edit production code, stage `.tickets/`, or commit literal home paths / tilde shortcuts. Always run `tk_cluster.py search` + `tk_cluster.py hygiene` against `$HOME/Work/dad_data` before and after filing tickets.

## DI Seams & Test Surface

- **Read-only micro-probe pattern:** Run throwaway `/private/tmp` probes (with `TMPDIR=/private/tmp` on macOS) to verify DuckDB/DataFusion suppression queries (`answers/tables/voter_roll_churn.sql`), Python suppression & ZIP filters (`tools/voter_panel_partner_kit/export_partner_churn.py`, `tools/nc_mail_arrival/suppression.py`, `tools/nc_mail_arrival/zip_filters.py`), `read.py` XML/JSON/CVR/`httpx.MockTransport` payloads, and `docspec` `[docspec-metric]` peaks without modifying tracked files or `out/`.
- **Required specialist verification commands:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py sync --repo-root "$HOME/Work/dad_data"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"`
  - `TICKETS_DIR="$HOME/Work/dad_data/.tickets" tk dep cycle`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Unbounded `gzip`/`bz2` in `r2_silver_intake` | Append line-anchored note to existing `sedi8dd-zg6q` | Filing a duplicate decompression ticket — splits ownership with active memory/spill hardening | `sedi8dd-zg6q` · `tools/r2_silver_intake/r2_silver_intake/compression_utils.py:72` |
| `county_errors.sql` sub-county audit | Verify live `answers/assets/upstream_errata.csv` before filing (`0` sub-county pollworker/mail rows) | Speculatively filing sub-county pollworker/mail tickets — only `turnout` & `registration` had sub-county errata (fixed in `4e3222c`) | `answers/tables/county_errors.sql` · `answers/assets/upstream_errata.csv` |
| `row_number() ... choice = 1` tables | Mark verified clean of Wave 3 fallback resurrection bug | Filing noise tickets on source/vintage priority rankings that do not suppress-then-fallback | `answers/tables/district_ballot_records.sql` · `answers/tables/mail_ballot_tracking.sql` · `answers/tables/state_mail_ballots.sql` |
| `export_partner_churn.py` (`2,363L`) & `read.py` (`1,528L`) fixes | Require sibling module extraction / ratchet discipline in ticket Design & AC | Adding validation inline inside `> 1,000L` god-files — violates `docs/CODE_STYLE.md` no-growth ratchet | `tools/voter_panel_partner_kit/export_partner_churn.py:861` · `read.py:787` |
| DataFusion OOM harvest | Measure `pool_reserved_peak` and `build_rows` directly via `docspec` | Speculative regex-only filing — high CTE fanout alone did not predict spill peak | `sources/survey_odd_offices.sql` · `sources/survey_proven_totals.sql` · `sources/survey_broken_lists.sql` |

## Refactor Backlog

- **Small follow-up twins verified at `4e3222c` (bundle into next owning-pod hygiene slices):**
  - `answers.py:131,253` (`917L`): explicit-`null` JSON dict accesses (`.get("extra_meta", {}).get(...)`, `.get("value", {}).get(...)`) can crash if a manifest/contract carries literal `null`; bundle with next `answers.py` hygiene slice.
  - `tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:68-69,219,337` (`3,418L`): tighten `_SHARDED_KEY_RE` and `_SEAL_KEY_RE` from `^...$` + `.match()` to `\A...\Z` + `.fullmatch()` (without growing the god-file).
  - Re-audit `site/src/server/topics.ts` companion coverage and re-check Wave 4 fixes once Wave 4 implementation branches merge to `main`.
