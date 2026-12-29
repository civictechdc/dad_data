# Ingestion Pod Brief (`docs/context/ingestion.md`)

- **Owned paths:** `read.py`, `sources/*` (excl. `survey_*`), `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_read_privacy.py`, `tests/test_contracts.py`, `tests/test_eric_membership.py`, `tests/test_precinct_towns.py`, `tests/test_notice_reason_shares.py`, `tests/test_state_survey_ratios.py`
- **Last verified commit:** `7f8edfa` with `dd-0rg5` review fixes (2026-12-29); counts of functions and tests at `0d5f8bb`
- **Expert pod:** `expert-ingestion`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`ddk run` orchestrates source ingestion from `project.ddk.json` (234 artifacts) and invokes `read.py` to download raw files and emit plain-text Arrow tables.
`read.py` (1,496L) **changes zero data values**: all cleaning, casting, and normalization live in SQL inside each source contract (`sources/*.json`, 173 non-survey `*.json` contracts / 190 non-survey files).
Four big formats stream incrementally out of ZIP/gzip archives via `read.py:STREAMED`; all other formats dispatch through `read.py:READERS`.
Privacy and XML-bomb guards fail closed before values leave `read.py`: `read.py:PRIVATE` stops on voter-identifying columns and `read.py:XML_FORBIDDEN` rejects DTD/entity declarations.
Custom table functions live in `functions/` (56 function subdirs + shared `functions/_eavs_core/` helper package); **0** `functions/` modules import `eavs` (all 56/56 pass DocSpec function tests; `pyproject.toml` holds the temporary `eavs` pin solely for `answers.py:347` until `seeufdd-159w` / `seeufdd-k5bb`, tracked in [eavs-upstream.md](eavs-upstream.md)).
Shared SQL/metadata fragments live in `shared/` (28 files), and `limits.json` caps ingestion at `compute_threads: 4` and 8 GiB memory/scratch.

## Architecture & Key Anchors

- `read.py:READERS` — format dispatch table (15 formats: `csv`, `cast_choices`, `cast_votes`, `excel`, `fixed`, `html`, `json`/`socrata`/`usaspending`/`arcgis`/`jsonapi`, `parquet`, `pdf`, `ranked_votes`, `xml`).
- `read.py:STREAMED` — formats unpacked incrementally (`csv`, `cast_choices`, `cast_votes`, `fixed`) to bound peak RAM.
- `read.py:PRIVATE` & `read.py:refuse_private_file` — case-insensitive voter-PII guard (allows aggregate year columns such as `births2020`); `refuse_private_file` centrally normalizes headers/keys via `column_name()` across every reader, including `cast_votes` (contest titles too), `cast_choices` (the whole header), JSON:API answers, and `ranked_votes` (recursively screening `CvrExport_*.json`, including top-level keys, `Original`/`Modified` even when inactive, `Marks`, and nested dicts). `read.py:_observed_keys` follows JSON to any depth and raises if it can't. `read.py:read_xml` screens attribute names in the whole file but element names only inside the rows it reads: IRS 990 files name an `SSN` element elsewhere, so screening every element would stop those sources.
- `read.py:_is_ignored_zip_member` & `read.py:_matching_zip_members` — wildcard ZIP archive filter normalizing `\` to `/` and skipping directory entries, `__MACOSX/` trees (case-insensitive), `._*` AppleDouble files, and `.DS_Store` across `files_inside()` and `read_ranked_votes()`, failing closed with `ValueError` when no real data member matches.
- `read.py:XML_FORBIDDEN` — rejects `<!DOCTYPE` and `<!ENTITY` before XML parsing.
- `read.py:MIRROR_KEY_RE` — strict SHA-256 content-addressed mirror key regex (`raw/dad_data_mirrors/<64-hex>/<filename>`).
- `read.py:rows_inside` & `read.py:beside` — archive extraction and side-by-side column join asserting duplicate columns match identically.
- `read.py:survey_inputs_digest` — re-exported from `publish_gates.py` (which owns `SURVEY_FILE_TABLE` and hashes `functions/says_no_answer` + `functions/county_key` too) for `publish.py` (`expert-quality-publish`) and `read.py`.
- `functions/_eavs_core/` — shared pure-Python/Arrow helpers (0 `eavs`/`loguru` imports, MIT-derived per `LICENSES/eavs_clc-MIT.txt`): `io_helpers.py` (129L), `fips_helpers.py` (158L), `sentinels.py` (255L), `coverage.py` (570L, `MIN_COVERAGE_SHARE = 0.80`), `topic_helpers.py` (407L, shared `RateSpec`, active-sibling joint subsets, year/key guards, `LIST_MAINTENANCE_METHODOLOGY_NOTE`).
- `functions/state_survey_ratios/rules.py:run_state_survey_ratios` — native 2020+ state-level survey ratios (`functions/state_survey_ratios/run.py:state_survey_ratios`, 0 `eavs`/`loguru` imports; `35L` thin DocSpec shell + `148L` `rules.py` + `444L` `uocava.py` + `237L` `equipment.py` + `426L` `topics.py` + `1,107L` `function.json` with 3 DocSpec tests; shares `functions/_eavs_core/*`, preserves `KEYS`/`OVERSEAS_COUNTS`/`without_partial_counts` re-exports for `tests/test_answer_tables.py`, zero `historical_geo_overrides.csv` or dead ERIC imports).
- `functions/notice_reason_shares/rules.py:compute_confirmation_notice_reason_shares` — native 2024+ 12-reason notice share rules (`functions/notice_reason_shares/run.py:notice_reason_shares`, 0 `eavs` imports; `290L` rules + `15L` thin DocSpec shell, shares `functions/_eavs_core/{io_helpers,fips_helpers,sentinels,coverage,topic_helpers}.py`).
- `functions/precinct_towns/rules.py:load_ct_town_table` & `functions/precinct_towns/assets/ct_town_planning_region_fips.csv` — native precinct-to-town matching and 169-town CT crosswalk (0 `eavs` imports; `546L` rules + `10L` thin DocSpec shell + `170L` 3-col CSV, exposes pure `run_precinct_towns`, shares `functions/_eavs_core/{io_helpers,fips_helpers}.py`).
- `functions/eric_membership/rules.py:derive_eric_cycle_membership` & `functions/eric_membership/eric_membership_timeline.csv` — native pure-Python/Arrow bitemporal ERIC timeline rules (`functions/eric_membership/run.py:eric_membership`, 0 `eavs` imports; `418L` rules + `19L` thin shell + `38L` CSV, MIT-derived per `LICENSES/eavs_clc-MIT.txt`).
- Config files: `project.ddk.json` (276L, 250 artifacts), `sources.odps.json` (247L), `limits.json` (`compute_threads: 4`, `batch_rows: 8192`).

## Invariants & Gotchas

- **Zero value mutation in `read.py`:** Never add statistical cleaning, sentinel mapping, or type coercion inside `read.py`; encode cleaning in contract SQL.
- **Ballot privacy.** A [method](../../sources/silver_cvr_ballot_method_rollup.json) total of zero is a reported value. A hidden total stays null, as do its agreement grades in the [ballot records](../../sources/silver_cvr_county_forensics_rollup.json) and [coverage](../../sources/silver_coverage_rollup.json) mirrors. The reader converts an empty `suppression_reason` to null.
- **Fail-closed PII stop:** `refuse_private_file` normalizes incoming names with `column_name()` and refuses the entire file even when a contract selects only non-PII columns (or when keys appear in inactive `ranked_votes` `Original`/`Modified` dicts). Do not weaken `read.py:PRIVATE`.
- **Wildcard ZIP hygiene:** `files_inside()` and `read_ranked_votes()` share `_matching_zip_members` / `_is_ignored_zip_member`, normalizing `\` -> `/` and skipping directories, `__MACOSX/`, `._*`, and `.DS_Store`, and raising `ValueError` when no real data member matches.
- **Pre-commit `sha256` verification & missing-`raw` recovery:** `fetch()` rejects invalid/null/empty `sha256` pins before I/O, validates pinned `sha256` before committing `raw` (for non-`by_hand` downloads, via sibling temp staging + `os.replace`) or writing `record_file` (including `by_hand` files), and re-fetches/prompts whenever `raw` is missing even if `record_file` exists.
- **Polite HTTP + robots:** `read.py` sends `USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"`, serializes per-host `Protego` robots checks (`_SITE_HOST_LOCKS`), caps `Retry-After` at 120s, and rejects HTML error stubs (`HTML_STUB`).
- **Exact mirror key format:** Changing `MIRROR_KEY_RE` breaks compatibility with archived R2 mirrors in `DEFAULT_RAW_R2_BUCKET` (`dad-spicygov-raw`).
- **DocSpec empty-column & year-coercion guards:** Survey columns absent from a source arrive as all-null columns; `notice_reason_shares` and `state_survey_ratios` share `functions/_eavs_core/topic_helpers.py:{drop_empty_data_columns,extract_valid_years,normalize_year_column}` to keep key columns intact, reject non-integer/boolean `Year` values, coerce valid `Year` to `Int64`, and return typed empty frames on empty/all-null inputs.
- **Upstream `eavs` pin cleanup:** All `functions/` modules have **0** `eavs` imports; `pyproject.toml` holds `eavs @ git+https://github.com/mikewolfd/eavs_clc@b670ddbd07...` solely until `answers.py:347` (`seeufdd-159w`) lands and `seeufdd-k5bb` removes the pin and temporary `pytest.importorskip("eavs")` parity tests.

## DI Seams & Test Surface

- Pure-Python dispatch: `READERS` maps format names to standalone readers accepting `(bytes | Path, read)`; `derive_eric_cycle_membership(..., timeline_path=...)`, `load_ct_town_table(ct_crosswalk_path=...)`, `run_notice_reason_shares`, and `run_state_survey_ratios` inject inputs directly with zero monkey-patching.
- Fast tests (`tests/test_read.py`, 1,838L, 77 test functions / 107 items; `tests/test_read_privacy.py`, 112L, 5 test functions / 8 items; `tests/test_contracts.py`, 453L, 8 test functions / 8 items; `tests/test_eric_membership.py`, 629L, 10 test functions / 37 items; `tests/test_precinct_towns.py`, 664L, 6 test functions / 6 items; `tests/test_notice_reason_shares.py`, 731L, 6 test functions / 6 items; `tests/test_state_survey_ratios.py`, 676L, 5 test functions / 6 items; total 117 test functions / 178 parametrized pytest items):
  - `uv run pytest tests/test_read.py tests/test_read_privacy.py tests/test_contracts.py tests/test_eric_membership.py tests/test_precinct_towns.py tests/test_notice_reason_shares.py tests/test_state_survey_ratios.py`
  - `uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json`
  - `uv run docspec --limits limits.json test-functions --catalog functions` (all 56/56 functions tested & passing; requires `docspec` binary).
- Cross-pod check: changes to `read.py:survey_inputs_digest` require running `uv run pytest tests/test_publish.py`; changes to `functions/state_survey_ratios/run.py` re-exports require running `uv run pytest tests/test_answer_tables.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Format dispatch | One-function-per-format in `READERS` | Monolithic reader switch — couples unrelated formats and hurts isolation | `read.py:READERS` |
| Polite HTTP retries | Per-host locks + `Protego` robots + jittered retries | Unthrottled parallel fetches — triggers portal `429`/`5xx` blocks | `read.py:_SITE_HOST_LOCKS` |
| `eavs` pin retention | Temporary pin to `b670ddbd07` solely until `answers.py:347` (`seeufdd-159w`) lands | Dropping `eavs` before `answers.py:347` migrates — breaks `answers.py:asset_file` fallback | [TRADEOFFS.md](TRADEOFFS.md) §1 · [eavs-upstream.md](eavs-upstream.md) |

## Refactor Backlog

- **Drop `eavs` pin (`tk` `seeufdd-k5bb`, blocked only on `seeufdd-159w`):** Remove pinned `mikewolfd/eavs_clc` from `pyproject.toml`/`uv.lock` and prune temporary `pytest.importorskip("eavs")` parity tests across `tests/test_{eric_membership,precinct_towns,notice_reason_shares,state_survey_ratios}.py`.
- **God-file seam extraction (`tk` `seicdd-w1e8`):** `read.py` (1,496L) mixes HTTP/robots/R2 mirror fetching, archive streaming, format readers, and privacy guards — apply no-growth ratchet and split along those seams by coordinating `answers.py:recipe()` and `.github/workflows/survey.yml`.
- **ERIC timeline unification (with `expert-site`):** Reconcile `functions/eric_membership/eric_membership_timeline.csv` (`MN` `2014-08-01`) vs `site/src/data/eric_membership_timeline.csv` (`MN` `2014-09-01`) once `seeufdd-k5bb` drops `eavs`.
- **Large contract config:** Review `functions/state_survey_ratios/function.json` (1,107L incl. 3 DocSpec tests) for repeated schema blocks if adding new survey metrics.
