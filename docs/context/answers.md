# Answers Pod Brief (`docs/context/answers.md`)

- **Owned paths:** `answers.py`, `answers_io.py`, `answers_receipts.py`, `answers/checked_answers.csv`, `answers/sources.json`, `answers/limits.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json`, `expected_changes.json`, `scripts/run_check_tests.py`, `tests/test_answers.py`, `tests/test_answer_tables.py`, `tests/test_answer_rules.py`, `tests/test_rates.py`, `tests/test_row_rules.py`, `tests/test_known_errors.py`, `tests/test_answer_guards.py`, `tests/test_district_spine_s2.py`, `tests/test_election_vendor_payments.py`, `tests/test_survey_series.py`, `tests/test_race_lists.py`, `tests/test_small_voter_groups.py`, `tests/test_voter_roll_churn.py`, `tests/test_stage_reconciliation.py`, `tests/test_silver_curated_topics_and_panels.py`, `tests/test_cd_manski_bounds.py`, `tests/test_legiscan_gold.py`, `tests/test_federated_rollups.py`, `tests/test_wave_s2s3_stitch.py`, `tests/conftest.py`
- **Last verified commit:** `8b31d4b` (2026-12-29)
- **Expert pod:** `expert-answers`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md)

## Mental Model

`answers.py` (`933L`) compiles SQL and job definitions under `answers/tables/` (`144` files: `140` `.sql`, `4` `.json`), metadata in `answers/sources.json` (`4,447L`, `181` entries), and contracts under `answers/contracts/` (`51` files matching `51` `answers.ddk.json` artifacts) into a single DocSpec job writing Parquet tables to `out/answers/`.
When every table builds from every source and passes rules, `answers.py` writes `out/answers/finished.json` containing table checksums and a code checksum so `publish.py` can verify completeness.
`--allow-missing` lets CI (`check.yml`) verify SQL syntax on public sources while leaving private or not-yet-uploaded Wave 2/3 mirror columns empty (skipping strict rule failures on absent inputs; `a5bdc2d` lets a new table be empty while `answers.py:without_files` finds a missing input, and `scripts/new_wrong_rows.py` lets it lack states or counties (the `every_` rules), whereas a previously populated table may do neither).
`publish.py` reads visitor copy from `columns.json` (`1,213L`), `plain_words.json` (`1,413L`), `questions.json` and `wording.json` (`1,624L`); each approved change in `expected_changes.json` applies to specific file checksums.
`scripts/run_check_tests.py` (`674L`) and `scripts/audit_table_checks.py` (`725L`) plant synthetic errors into DuckDB panels to prove survey check SQL catches known defect classes.
`answers/limits.json` pins `compute_threads: 1` (8 GiB memory/scratch, `batch_rows: 8192`) for deterministic, low-RAM answer builds.

## Architecture & Key Anchors

- `answers.py:job` / `answers.py:recipe` (`933L`) — `job` compiles the DocSpec job from `answers/tables/`, `answers/sources.json`, and `answers/contracts/`; `recipe` delegates to `answers_receipts.py` to hash all build code, SQL, assets, contracts, and `uv.lock` for `finished.json`.
- `answers.py:unused_corrections` — detects stale entries in `answers/assets/table_corrections.csv` (`93L`), never `answers/assets/corrections.csv` (`43,612L`); `main()` unlinks stale `unused_corrections.parquet` pre-run and skips reading it when not planned.
- `answers.py:literal` / `answers.py:_column_kind` — cached schema-aware fail-closed SQL literal quoting for `SOURCES` and `CONTRACTS`, with untyped leading-zero-safe fallback for uncontracted intermediate `TABLES`.
- `answers.py:expand`, `answers.py:REASONS`, `answers.py:wrong_rows`, `answers.py:finished` — `{each RULE in SOURCE: ...}` expansion, `answers/checked_answers.csv` review justifications, bounded DuckDB contract rule evaluation, and `finished.json` verification.
- `answers_io.py` (`180L`) — `download_published_file` and `fetch_published_manifest` share one pooled client with bounded retries and SHA-256 checks; `open_check_duckdb` opens the bounded session (`answers_receipts.py:recipe` hashes both sibling modules).
- `answers_receipts.py` (`176L`) — pure receipt, input-digest, and `--allow-missing` completeness helpers (`recipe`, `finished`, `files_read`, `files_built`, `empty_tables`, `without_files`, `allow_missing_summary`) with zero DuckDB/HTTP/`answers` imports; `answers.py` re-exports thin wrappers and `scripts/new_wrong_rows.py` fails closed when `before` lacks a non-empty `Tables with rows:` baseline.
- `answers/tables/known_errors.sql` (`140L`), `state_errors.sql` (`39L`), `county_errors.sql` (`11L`), `office_errors.sql` (`24L`) — places errata via `is_statewide` and `is_whole_county`, scoping `county_errors` strictly to `is_whole_county` and keying `office_errors` on `canonical_geo_id` so `answers/tables/mart_9_vcu_jurisdictions.sql` surfaces WI/IL/ME non-10-digit local office-years.
- `answers/tables/election_vendor_payments.sql` (`21L`) & `answers/tables/mart_6_governance_finance_shocks.sql` (`60L`) — rolls odd-year county vendor payments into `Year + Year % 2`, excludes statewide `county_fips_2022 IS NULL` rows, segregates paid disbursements / Chicago BoEC cash / contract ceilings, and gates `liberty_vote_rebrand_flag` on calendar year `>= 2025`.
- `answers/tables/mail_ballot_totals.sql` (`149L`), `mail_lifecycle_funnel_7state.sql` (`38L`), `county_election_budgets_harmonized.sql` (`193L`), `county_polling_places.sql` (`41L`), `district_rates.sql` (`178L`) — enforce FL 2024 mail masking, `>= 90%` voter coverage (`few_answered`), `excluded_share >= 0.10`, and `LEFT ANTI JOIN` coarser-grain suppression guards; `district_rates.sql` & `district_ballot_records.sql` now include all `5` territory delegates (AS/GU/MP/PR/VI -> `441` CDs; `2484ae1`).
- **Wave 2–3 Gold answer tables landed & stitched (`bee2af4..213fd59`):**
  - `answers/tables/dim_postal_district.sql` (`7L`, `bee2af4`, `dd-d4js` closed) — bridges `usps_district_tail_variance_fy21_fy26` and `usps_spm_zcta3`.
  - `answers/tables/stage_reconciliation_county.sql` (`112L`, `73902c7`) — reconciles ENR, CVR forensics/method, and EAVS turnout across counties/elections (`tests/test_stage_reconciliation.py` `360L`).
  - `answers/tables/me_absentee_panel_cohorts.sql` (`20L`), `answers/tables/ut_nvra_panel_cohorts.sql` (`9L`), `answers/tables/nv_washoe_mail_cure_transit.sql` (`25L`) (`d517893`, `55d45bd`) — `k>=11` Ring-1 panel cohort Gold tables (`tests/test_silver_curated_topics_and_panels.py` `537L`).
  - `answers/tables/cd_zcta_manski_bounds.sql` (`97L`, `2484ae1`, `fa6f64c`) — Census 2020 block-VAP ZCTA-to-CD Manski bounds (`tests/test_cd_manski_bounds.py` `703L`).
  - `answers/tables/state_election_legislation.sql` (`87L`, `c95637d`, `fa6f64c`) — LegiScan GAITS Pro 2007–2027 state election bills & rollcalls (`tests/test_legiscan_gold.py` `587L`).
  - `answers/tables/federal_voting_judges_summary.sql` (`76L`, `b525221`, `6b28ca7`, `213fd59`) — FJC bench metadata joined to Purcell litigation with pre-1988 FJC appointment guard (`tests/test_federated_rollups.py` `959L`, `tests/test_wave_s2s3_stitch.py` `268L`).
- `answers.ddk.json` (`61L`, `51` artifacts), `answers/sources.json` (`4,447L`, `181` entries), `answers/tables/survey_answer_codes.sql` (`8L`), `answers/tables/timeseries_codes.sql`, `scripts/run_check_tests.py:evaluate_checks`, `expected_changes.json` (`1L` when empty).

## Invariants & Gotchas

- **Precinct reporting (`dwg-s565` closed, `d961b2b`, `da3a9df`):** In `answers/contracts/enr_ballot_mode_county_summary.json`, `all_precincts_reported` compares precinct counts; in `answers/contracts/silver_election_data_coverage.json`, `enr_all_precincts_reported` uses ALL-row conjunction (true only when every matching results row meets that test). Neither establishes certification; `answers/sources.json` keeps read-only `from` fallbacks so pinned legacy R2 mirrors still build cleanly.
- **Cross-pod asset boundary:** `answers/assets/**` is owned by `expert-quality-publish` — coordinate corrections/errata changes via `tk` tickets rather than editing directly.
- **`finished.json` integrity gate & single-threaded determinism:** Keep `answers/limits.json` at `compute_threads: 1`; rebuilding a single table or editing code without a full build invalidates `finished.json` and causes `publish.py` to fail closed.
- **Visitor copy & `expected_changes.json`:** New tables require `wording.json` (and `columns.json` if contracts omit column descriptions); `plain_words.json` maps old contract text -> plain words. Bind `expected_changes.json` to `base` + `file` SHA-256 hashes and reset after publishing.
- **General election archives & pre-1988 FJC guard:** `answers/contracts/numbers_by_state.json` excludes the four Silver archive columns in `mart_5_tech_audits_certification` from `not_far_above_before`/`numbers_still_there`, and `213fd59` enforces the pre-1988 FJC guard on `federal_voting_judges_summary`.
- **District & cast vote records:** Only rows with general ballots determine contest scope in `answers/tables/district_ballot_records.sql`; `answers/tables/ballot_records.sql` admits Silver county rows only with positive single-winner evaluations and a reported residual count; hidden ballot totals stay null with empty agreement grades (`tests/test_silver_gold_wave_g2.py`).
- **Contract count parity:** Every table artifact in `answers.ddk.json` (`51`) matches `answers/contracts/` (`51`).
- **Error-placement invariants:** Keep CTE names lowercase (`[a-z]\w*`) in `answers/tables/known_errors.sql`, preserve `array_has(string_to_array(marks, ';'), 'answers_lost')`, exclude `NULL` `marks`, never escalate empty-`places` local errata to `state_errors.sql` or `is_whole_county=true`, and keep `true AS any_error` on `county_errors.sql`/`office_errors.sql`.
- **Postal districts need `dim_postal_district`:** Weekly scores write `DE-PA2` and quarterly reports `De-Pa2`, so joining `district_name` directly matches 0 rows.
- **Provisional & impossible mail rules:** Divide provisional rejections by outcomes (`functions/provisional_outcomes/function.json`, EAC Appendix D) per office before summing. Exclude offices/counties failing `functions/impossible_mail/function.json` or `functions/mail_rejections_unsure/function.json` (`< 1%` tolerance, matching `site/src/server/state-rate-math.ts:impossibleMail`).
- **A marked answer counts in a total, not in a share:** `answers/tables/jurisdictions.sql` names an office's marked numbers in `wrong_answer`, without those that only stand on another office's row (`cause` `rows`), because a county adds both rows. `answers/tables/county_unmarked_rows.sql` leaves them out, and `answers/tables/county_rates.sql` calls the county partly counted. `answers/tables/county_rows.sql` keeps the number for totals unless the county's own total is marked. For states, `answers/tables/state_survey_ratios.json` reads `answers/tables/state_unmarked_rows.sql` without them, and `answers/tables/state_survey_counts.json` calls the same function on the numbers as filed. The site does the same (`site/src/server/held-back.ts`).
- **`k >= 11` disclosure & voter-list rules:** Never show a group of 1–10 voters or a residual/gap that reveals it (`functions/enough_voters/function.json`, `functions/enough_left_over/function.json`, `tests/test_voter_roll_churn.py`); a voter-list score needs its own two list copies and never inherits `EAVS_PUBLIC_DOMAIN`.
- **Small counties, trends, comments, 2024 split questions & race lists:** `mart_2_mail_rejection_lost_votes.sql` adds empirical Bayes ranking estimates (`functions/prior_weight`, `functions/adjusted_rate`) without replacing raw counts; `transparency_trend_state.sql` compares shared questions (`268` all / `31` of `42` main); `survey_office_comments.sql` follows `sources/survey_comments.json` & `answers/assets/survey_comment_topics.csv`; `continuity_series_state.sql` merges 2024 A4d+A4e and A10c+A10b only (excluding AK); `functions/shared_race_list/function.json` refuses mixed/unstated race taxonomies (`tests/test_race_lists.py`).
- **Long queries & FD-safe downloads:** Put repeated question lists in arrays rather than expanding `{each ...}` eight times (67s -> 11s); `published()` adopts `mkstemp` FDs via `os.fdopen(fd, "wb")` before `httpx.stream(...)`.

## DI Seams & Test Surface

- `answers.py` exposes composable pure helpers (`recipe`, `unused_corrections`, `wrong_rows`, `finished`) imported directly by `publish.py` and tests.
- `scripts/run_check_tests.py:evaluate_checks(seed, run_date)` accepts deterministic seeds/dates for reproducible synthetic DuckDB tests.
- Fast tests:
  - `uv run pytest tests/test_answers.py tests/test_answer_tables.py tests/test_answer_rules.py tests/test_rates.py tests/test_row_rules.py tests/test_known_errors.py tests/test_answer_guards.py tests/test_district_spine_s2.py tests/test_election_vendor_payments.py tests/test_survey_series.py tests/test_race_lists.py tests/test_small_voter_groups.py tests/test_voter_roll_churn.py`
  - `uv run pytest tests/test_stage_reconciliation.py tests/test_silver_curated_topics_and_panels.py tests/test_cd_manski_bounds.py tests/test_legiscan_gold.py tests/test_federated_rollups.py tests/test_wave_s2s3_stitch.py tests/test_silver_gold_wave_g2.py`
  - `uv run ddk check answers.ddk.json` and full SQL dry-run `uv run python answers.py --allow-missing` (requires `docspec`).
- `tests/conftest.py:build` (`64L`) builds answer tables from synthetic rows in DocSpec and DuckDB; `tests/conftest.py:source` fills omitted columns.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Build orchestration | One DocSpec job in `answers.py` | Per-table build scripts — complicates cross-table lineage and atomic `finished.json` checks | `answers.py:recipe` · [TRADEOFFS.md](TRADEOFFS.md) §6–§7 |
| Visitor copy rewrites | `plain_words.json` exact-string rewrite map | Mutating contract text directly — yields automatically when upstream wording changes | `plain_words.json` |
| Racial gaps where groups hide numbers | None, so 2 of 101 real lists have gaps | Two or more groups with 11 left over each — still leaks small-group counts on edge splits | `tests/test_voter_roll_churn.py:test_groups_cannot_hide_their_numbers_behind_each_other` |
| Survey-check testing | Synthetic `PlantedError` DuckDB harness | Relying only on live source defects — misses regressions when live inputs are clean/absent | `scripts/run_check_tests.py:evaluate_checks(seed, run_date)` |

## Refactor Backlog

- **`answers.py` watch (`933L` — 67 lines under `1,000L` cap):** Receipt, digest, and `--allow-missing` summary helpers now live in `answers_receipts.py` (`176L`); keep carving cohesive seams rather than growing `answers.py` back toward `1,000L`.
- **Large metadata file:** `answers/sources.json` (`4,447L`, `181` entries) is hard to review in diffs — group cleanly and verify schema invariants via focused tests.
- **Test file no-growth ratchets:** `tests/test_answer_tables.py` (`1,821L`), `tests/test_answers.py` (`1,043L`, newly over `1,000L` cap), and `tests/test_silver_gold_wave_g2.py` (`1,008L`, newly over `1,000L` cap) may not grow; put new suites in dedicated modules (following `tests/test_wave_s2s3_stitch.py` `268L`, `tests/test_stage_reconciliation.py` `360L`, `tests/test_cd_manski_bounds.py` `703L`).
