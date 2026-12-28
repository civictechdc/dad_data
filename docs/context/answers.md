# Answers Pod Brief (`docs/context/answers.md`)

- **Owned paths:** `answers.py`, `answers/checked_answers.csv`, `answers/sources.json`, `answers/limits.json`, `answers/tables/`, `answers/contracts/`, `answers.ddk.json`, `columns.json`, `plain_words.json`, `wording.json`, `expected_changes.json`, `scripts/run_check_tests.py`, `tests/test_answers.py`, `tests/test_answer_tables.py`, `tests/test_answer_rules.py`, `tests/test_rates.py`, `tests/test_row_rules.py`, `tests/test_known_errors.py`, `tests/test_answer_guards.py`, `tests/test_district_spine_s2.py`, `tests/test_election_vendor_payments.py`
- **Last verified commit:** `91fd24b` (2026-12-28) for Silver coverage, district ballots, and `dd-nupv` CVR residuals
- **Expert pod:** `expert-answers`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md)

## Mental Model

`answers.py` (917L) compiles SQL under `answers/tables/` (128 files), metadata in `answers/sources.json` (3,977L, 159 entries), and contracts under `answers/contracts/` (36 files) into a single DocSpec job writing Parquet tables to `out/answers/`.
When every table builds from every source and passes rules, `answers.py` writes `out/answers/finished.json` containing table checksums and a code checksum so `publish.py` can verify completeness.
`--allow-missing` lets CI (`check.yml`) verify SQL syntax on public sources while leaving private-source columns empty (skipping strict rule failures on absent inputs).
`publish.py` reads visitor copy from `columns.json`, `plain_words.json` and `wording.json`. Each approved change in `expected_changes.json` applies to specific file checksums.
`scripts/run_check_tests.py` (645L) plants synthetic errors into a DuckDB panel to prove survey check SQL catches known defect classes without relying on real-world data alone.
`answers/limits.json` pins `compute_threads: 1` (8 GiB memory/scratch, `batch_rows: 8192`) for deterministic, low-RAM answer builds.

## Architecture & Key Anchors

- `answers.py:job` / `answers.py:recipe` — `job` compiles the DocSpec job from `answers/tables/`, `answers/sources.json`, and `answers/contracts/`; `recipe` hashes all build code, SQL, assets, contracts, and `uv.lock` for `finished.json`.
- `answers.py:unused_corrections` — detects stale entries in `answers/assets/table_corrections.csv` (93L), never `answers/assets/corrections.csv` (43,410L, checked by `tests/test_corrections.py` / survey rules); `main()` unlinks stale `unused_corrections.parquet` pre-run and skips reading it when not planned.
- `answers.py:literal` / `answers.py:_column_kind` — cached schema-aware fail-closed SQL literal quoting for `SOURCES` and `CONTRACTS` (rejecting unknown columns/kinds and splitting `integer` vs. `number` so string FIPS codes like `'09110'`/`'18141'` stay quoted and floats never truncate integers), with untyped leading-zero-safe fallback for uncontracted intermediate `TABLES`.
- `answers.py:expand` — expands `{each RULE in SOURCE: ...}` across both string and dict-configured column specs in `answers/sources.json`, raising `ValueError` on empty matches.
- `answers.py:REASONS` — loads `answers/checked_answers.csv` (pod-owned review justifications for answered check exceptions).
- `answers.py:wrong_rows` — executes answer-contract row rules against built Parquet files (reused directly by `publish.py`).
- `answers.py:finished` — validates/loads `out/answers/finished.json` provenance record (table + code checksums).
- `answers/tables/known_errors.sql` (140L), `answers/tables/state_errors.sql` (39L), `answers/tables/county_errors.sql` (11L), `answers/tables/office_errors.sql` (24L) — places errata using `is_statewide` and `is_whole_county`, scoping `county_errors.{registration_error,mail_swap,turnout_error}` strictly to `is_whole_county` while keying `office_errors` on `canonical_geo_id` (preserving `max(fips_10_digit)`, excluding 5-digit county rows and official `action='set'` repaired `turnout_tot` rows like `CT_2024_TURNOUT_ANOMALY`), so `answers/tables/mart_9_vcu_jurisdictions.sql` (88L) joins on `canonical_geo_id` and surfaces 421 WI/IL/ME non-10-digit local office-years; resolves empty-`places` and uncovered mixed-place local errata via `corrections` (`eavs_geo_bridge`/`split_cities`) and PLACE-coded municipal boards via `historical_places` and `ct_towns` (keeping 9 legacy statewide `multi_jurisdiction` exceptions and empty-`places` `statewide`/`territory_statewide` overrides in `answers/tables/state_errors.sql` without dual-emitting to `county_errors`).
- `answers/tables/election_vendor_payments.sql` (21L) & `answers/tables/mart_6_governance_finance_shocks.sql` (60L) — rolls odd-year county vendor payments into the next federal election cycle (`Year + Year % 2`), filters out statewide `county_fips_2022 IS NULL` rows, keeps paid disbursements (`vendor_contract_usd`), Chicago BoEC cash (`chicago_boec_vendor_cash_usd`), and contract limits (`vendor_ceiling_award_usd`) strictly segregated, and gates `liberty_vote_rebrand_flag` strictly on calendar payment year `>= 2025`.
- `answers/tables/mail_ballot_totals.sql` (149L) & `answers/tables/mail_lifecycle_funnel_7state.sql` (38L) — `fl_flags` / `fl_clean` mask all 23 FL 2024 EAVS mail columns through both `wrong_row` and `wrong_county` (preserving `NULL` on single-column `signature`/`unsigned` buckets and tracking `late_blanked`/`envelope_blanked` for multi-column sums so blanked buckets never coalesce to `0.0`), and `mail_lifecycle_funnel_7state.sql` separates `parts_fit` (sum of known non-null buckets `<= rejected`) from strict `explained` (all 4 buckets non-null) so valid sibling buckets remain visible while `rej_other_admin` stays `NULL` whenever any bucket is blanked.
- `answers/tables/county_election_budgets_harmonized.sql` (193L) & `answers/tables/county_polling_places.sql` (41L) — gate county voter/ballot denominators and polling-place totals (`active`, `turnout`, `election_day`, `early`, `mail_combined`, `precincts`, `sites`, `early_sites`, `workers`, plus pairwise `voters_per_site` / `active_per_site`) with `few_answered` (`>= 90%` voter coverage), matching `county_totals.sql`.
- `answers/tables/district_rates.sql` (171L) — applies `state_errors`, `county_errors` (`is_whole_county`-scoped), `office_errors` (single-town `registration_error`/`mail_swap`/`turnout_error`), and `excluded_share >= 0.10` across county, town, and at-large state branches; `state_agg` / `state_counts` enforces pairwise non-null matching and `few_answered` `90%` coverage on at-large state rates; `town_cds` and `county_states` `LEFT ANTI JOIN` guards block coarser-grain fallback (`choice=1->3`, `choice=3->4`) from resurrecting suppressed metrics.
- `answers.ddk.json` (45L, 35 artifacts) — DDK manifest checked in CI (`ddk check answers.ddk.json`).
- `scripts/run_check_tests.py:evaluate_checks` & `scripts/run_check_tests.py:PlantedError` — synthetic DuckDB fault-injection harness verifying survey rules catch planted bugs.
- `answers/sources.json` (3,976L, 159 entries) — maps answer table inputs to source contracts and schemas.
- `publish.py:add_sources` takes public warnings and publisher keys from `wording.json` and looks up credits and license terms in `publishers.json`.
- `expected_changes.json` (1L when empty) — checksum-pinned `ddk compare --accept` overrides; clear after publishing.

## Invariants & Gotchas

- **Cross-pod asset boundary:** `answers/assets/**` is owned by `expert-quality-publish` even though `answers/` holds the directory — coordinate corrections/errata changes via `tk` tickets instead of editing `answers/assets/**` directly.
- **`finished.json` integrity gate:** Rebuilding a single table or editing code without running a full build invalidates `finished.json` and causes `publish.py` (including rehearsals) to fail closed.
- **Deterministic single-threaded build:** Keep `answers/limits.json` at `compute_threads: 1` unless full reproducibility and peak-RAM measurements pass on CI (`ubuntu-latest`, 45m cap).
- **Visitor copy lives in JSON catalogs, not `site/`:** New tables require entries in `wording.json` (and `columns.json` if contracts omit column descriptions); `plain_words.json` maps old contract text -> plain words so updated contract text publishes verbatim.
- **General election archives.** Coverage varies by election, so `answers/contracts/numbers_by_state.json` excludes the four archive columns in `mart_5_tech_audits_certification` (`silver_official_audit_pdf_count`, `silver_official_canvass_pdf_count`, `silver_official_cvr_jurisdiction_count`, `has_silver_official_cvr`) from `not_far_above_before` and `numbers_still_there`. The survey counts still get both checks.
- **District ballots.** Only rows with general ballots determine contest scope in `answers/tables/district_ballot_records.sql`. A county can still contribute ranked ballots separately. `tests/test_silver_gold_wave_g2.py` covers district totals and public archive warnings.
- **`expected_changes.json` must stay scoped:** Always bind `base` and `file` SHA-256 hashes (and `group` when restricted to one state/year) and reset `expected_changes.json` after publishing.
- **Cast vote records:** `answers/tables/ballot_records.sql` admits Silver county rows only with positive single-winner evaluations and a reported residual count. `answers/tables/district_ballot_records.sql` weights both counts by the same district share before computing the rate for `mart_8`. The [county summary](../../answers/contracts/cvr_county_forensics_summary.json) explains which contests qualify.
- **Contract count parity:** Every table artifact in `answers.ddk.json` (36) matches `answers/contracts/` (36).
- **Error-placement invariants:** Keep CTE names lowercase (`[a-z]\w*`) in `answers/tables/known_errors.sql` so `answers.py:table_step` discovers leaf sources, normalize `code(scope)`, keep exact `array_has(string_to_array(marks, ';'), 'answers_lost')` spelling for `tests/test_corrections.py:MARKS`, exclude `NULL` `marks`, never escalate empty-`places` local errata (or `level='county_total'` / municipal-board / merged-city overrides like VA `51515->51019`) to `answers/tables/state_errors.sql` or `is_whole_county=true`, and keep `true AS any_error` on `answers/tables/county_errors.sql` / `answers/tables/office_errors.sql` for `mart_9_vcu_jurisdictions.sql` parity.
- **Postal districts need `dim_postal_district`:** weekly scores write `DE-PA2` and quarterly reports `De-Pa2`, so joining their `district_name` columns directly matches 0 rows. A `unique` column in a new table's contract becomes a second key in the catalog (`publish.py:keys_of`), which DDK needs for a `many_to_one` link to it.
- **Provisional rates divide by outcomes, not ballots cast:** use `functions/provisional_outcomes/function.json` (EAC Appendix D, `E1d ÷ (E1b + E1c + E1d + E1e)`), which is empty where an office gave only its rejected ballots. `answers/tables/district_rates.sql` and `answers/tables/mart_9_vcu_jurisdictions.sql` use it; `answers/tables/state_totals.sql` has no provisional rate.
- **Small counties' rates:** `answers/tables/mart_2_mail_rejection_lost_votes.sql` adds a likely range (`functions/wilson_bound/function.json`) and a rate adjusted for county size (`functions/prior_weight/function.json`, `functions/adjusted_rate/function.json`: beta-binomial empirical Bayes, fitted per year). The fit sits there and not in `answers/tables/county_rates.sql`, because only there is a rate left out when a county's mail counts contradict each other. The adjusted rate is an estimate for ranking and never replaces `eavs_mail_rej_tot` and `eavs_mail_ret`.
- **FD-safe downloads & empty rule sets:** `published()` adopts `mkstemp` FDs with `os.fdopen(fd, "wb")` before `httpx.stream(...)` so HTTP errors close the FD and unlink the temp file; `unused_reasons()` handles empty `rules` without invalid SQL.

## DI Seams & Test Surface

- `answers.py` exposes composable pure helpers (`recipe`, `unused_corrections`, `wrong_rows`, `finished`) imported directly by `publish.py` and tests.
- `scripts/run_check_tests.py:evaluate_checks(seed, run_date)` accepts deterministic seeds/dates for reproducible synthetic DuckDB tests.
- Fast tests (101 test functions across 8 files; 338 parametrized pytest items):
  - `uv run pytest tests/test_answers.py tests/test_answer_tables.py tests/test_answer_rules.py tests/test_rates.py tests/test_row_rules.py tests/test_known_errors.py tests/test_answer_guards.py tests/test_district_spine_s2.py tests/test_election_vendor_payments.py`
  - `uv run ddk check answers.ddk.json`
  - Full SQL dry-run: `uv run python answers.py --allow-missing` (requires `docspec`).
- Watch `tests/test_answer_tables.py` (2,003L, 39 test functions) — keep `<= 2,050L`; focused suites live in `tests/test_rates.py` (142L), `tests/test_known_errors.py` (951L, 5 funcs), `tests/test_answer_guards.py` (910L, 5 funcs), `tests/test_district_spine_s2.py` (356L, 4 funcs), and `tests/test_election_vendor_payments.py` (316L, 4 funcs).
- File breakdown: `tests/test_answers.py` (640L, 30 funcs), `tests/test_answer_tables.py` (2,003L, 39 funcs), `tests/test_answer_rules.py` (392L, 10 funcs), `tests/test_row_rules.py` (134L, 3 funcs), `tests/test_known_errors.py` (951L, 5 funcs), `tests/test_answer_guards.py` (910L, 5 funcs), `tests/test_district_spine_s2.py` (356L, 4 funcs), `tests/test_election_vendor_payments.py` (316L, 4 funcs).

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Build orchestration | One DocSpec job in `answers.py` | Per-table build scripts — complicates cross-table lineage and atomic `finished.json` checks | `answers.py:recipe` · [TRADEOFFS.md](TRADEOFFS.md) §6–§7 |
| Visitor copy rewrites | `plain_words.json` exact-string rewrite map | Mutating contract text directly — yields automatically when upstream wording changes | `plain_words.json` |
| Survey-check testing | Synthetic `PlantedError` DuckDB harness | Relying only on live source defects — misses regressions when live inputs are clean/absent | `scripts/run_check_tests.py:evaluate_checks(seed, run_date)` |

## Refactor Backlog

- **Large metadata file:** `answers/sources.json` (3,977L) is hard to review in diffs — consider verifying schema invariants via a concise validator or grouping cleanly when touching entries.
- **`answers.py` growth watch (917L):** Keep below ~1,000L; carve recipe assembly vs. verification/checksum helpers if adding new CLI modes.
- **Test file sizing:** `tests/test_answer_tables.py` (2,003L) is the largest root test file; avoid adding unrelated table suites there when a focused `test_*.py` module fits better.
