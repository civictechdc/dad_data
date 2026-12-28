# Ingestion Pod Brief (`docs/context/ingestion.md`)

- **Owned paths:** `read.py`, `sources/*` (excl. `survey_*`), `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_contracts.py`, `tests/test_eric_membership.py`, `tests/test_precinct_towns.py`, `tests/test_notice_reason_shares.py`
- **Last verified commit:** `2054293` (2026-12-28)
- **Expert pod:** `expert-ingestion`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`ddk run` orchestrates source ingestion from `project.ddk.json` (230 artifacts) and invokes `read.py` to download raw files and emit plain-text Arrow tables.
`read.py` (1,528L) **changes zero data values**: all cleaning, casting, and normalization live in SQL inside each source contract (`sources/*.json`, 169 non-survey `*.json` contracts / 186 non-survey files).
Four big formats stream incrementally out of ZIP/gzip archives via `read.py:STREAMED`; all other formats dispatch through `read.py:READERS`.
Privacy and XML-bomb guards fail closed before values leave `read.py`: `read.py:PRIVATE` stops on voter-identifying columns and `read.py:XML_FORBIDDEN` rejects DTD/entity declarations.
Custom table functions live in `functions/` (47 function subdirs + shared `functions/_eavs_core/` helper package); only **1** still imports the pinned `eavs` package from `pyproject.toml` (`state_survey_ratios`; tracked in [eavs-upstream.md](eavs-upstream.md)).
Shared SQL/metadata fragments live in `shared/` (28 files), and `limits.json` caps ingestion at `compute_threads: 4` and 8 GiB memory/scratch.

## Architecture & Key Anchors

- `read.py:READERS` — format dispatch table (15 formats: `csv`, `cast_choices`, `cast_votes`, `excel`, `fixed`, `html`, `json`/`socrata`/`usaspending`/`arcgis`/`jsonapi`, `parquet`, `pdf`, `ranked_votes`, `xml`).
- `read.py:STREAMED` — formats unpacked incrementally (`csv`, `cast_choices`, `cast_votes`, `fixed`) to bound peak RAM.
- `read.py:PRIVATE` & `read.py:refuse_private_file` — case-insensitive voter-PII guard (allows aggregate year columns such as `births2020`); `refuse_private_file` centrally normalizes headers/keys via `column_name()` across every reader, including `cast_votes`, `cast_choices`, and `ranked_votes` (which recursively screens `CvrExport_*.json`, including top-level keys, `Original`/`Modified` even when inactive, `Marks`, and nested dicts, via `_observed_keys(..., max_depth=16)`).
- `read.py:XML_FORBIDDEN` — rejects `<!DOCTYPE` and `<!ENTITY` before XML parsing.
- `read.py:MIRROR_KEY_RE` — strict SHA-256 content-addressed mirror key regex (`raw/dad_data_mirrors/<64-hex>/<filename>`).
- `read.py:rows_inside` & `read.py:beside` — archive extraction and side-by-side column join asserting duplicate columns match identically.
- `read.py:survey_inputs_digest` — input digest imported by `publish.py` (`expert-quality-publish`) to ensure survey rules ran against current inputs.
- `functions/_eavs_core/` — shared pure-Python/Arrow helpers (0 `eavs`/`loguru` imports, MIT-derived per `LICENSES/eavs_clc-MIT.txt`): `io_helpers.py` (129L), `fips_helpers.py` (158L), `sentinels.py` (255L), `coverage.py` (570L, `MIN_COVERAGE_SHARE = 0.80`).
- `functions/notice_reason_shares/rules.py:compute_confirmation_notice_reason_shares` — native 2024+ 12-reason notice share rules (`functions/notice_reason_shares/run.py:notice_reason_shares`, 0 `eavs` imports; 399L rules + 15L thin DocSpec shell, shares `functions/_eavs_core/{io_helpers,fips_helpers,sentinels,coverage}.py`, exposes pure `run_notice_reason_shares` and `finalize_notice_reason_shares` DI seams, preserves key columns when dropping all-null data columns, validates finite non-bool integer `Year`, and guards empty/all-null `Year` or `State_Abbr`).
- `functions/state_survey_ratios/run.py:KEYS` — **sole remaining** `functions/` `eavs` import (7 helpers from `eavs.state_topic_metrics`, 90L; config in `functions/state_survey_ratios/function.json`, 712L).
- `functions/precinct_towns/rules.py:load_ct_town_table` & `functions/precinct_towns/assets/ct_town_planning_region_fips.csv` — native precinct-to-town matching and 169-town CT crosswalk (0 `eavs` imports; 546L rules + 10L thin DocSpec shell + 170L 3-col CSV, exposes pure `run_precinct_towns`, validates ASCII `09`-prefixed CT FIPS, shares `functions/_eavs_core/{io_helpers,fips_helpers}.py`).
- `functions/eric_membership/rules.py:derive_eric_cycle_membership` & `functions/eric_membership/eric_membership_timeline.csv` — native pure-Python/Arrow bitemporal ERIC timeline rules (`functions/eric_membership/run.py:eric_membership`, 0 `eavs` imports; 418L rules + 38L CSV, MIT-derived per `LICENSES/eavs_clc-MIT.txt`).
- Config files: `project.ddk.json` (256L, 230 artifacts), `sources.odps.json` (227L), `limits.json` (`compute_threads: 4`, `batch_rows: 8192`).

## Invariants & Gotchas

- **Zero value mutation in `read.py`:** Never add statistical cleaning, sentinel mapping, or type coercion inside `read.py`; encode cleaning in contract SQL.
- **Fail-closed PII stop:** `refuse_private_file` normalizes incoming names with `column_name()` and refuses the entire file even when a contract selects only non-PII columns (or when keys appear in inactive `ranked_votes` `Original`/`Modified` dicts). Do not weaken `read.py:PRIVATE`.
- **Pre-commit `sha256` verification & missing-`raw` recovery:** `fetch()` rejects invalid/null/empty `sha256` pins before I/O, validates pinned `sha256` before committing `raw` (for non-`by_hand` downloads, via sibling temp staging + `os.replace`) or writing `record_file` (including `by_hand` files), and re-fetches/prompts whenever `raw` is missing even if `record_file` exists.
- **Polite HTTP + robots:** `read.py` sends `USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"`, serializes per-host `Protego` robots checks (`_SITE_HOST_LOCKS`), caps `Retry-After` at 120s, and rejects HTML error stubs (`HTML_STUB`).
- **Exact mirror key format:** Changing `MIRROR_KEY_RE` breaks compatibility with archived R2 mirrors in `DEFAULT_RAW_R2_BUCKET` (`dad-spicygov-raw`).
- **DocSpec empty-column quirk:** Survey columns absent from a source arrive as all-null columns; `notice_reason_shares` strips only all-null non-key data columns (preserving key columns for `State_Abbr` guards and 4-tuple sentinel fallbacks) and returns a typed empty frame when `survey`, `Year`, or `State_Abbr` is empty/all-null.
- **Upstream `eavs` pin fragility:** `pyproject.toml` pins `eavs @ git+https://github.com/mikewolfd/eavs_clc@b670ddbd07...`; updating that SHA before migrating `state_survey_ratios` (`seeufdd-zuxy`) breaks `functions/state_survey_ratios/run.py`.

## DI Seams & Test Surface

- Pure-Python dispatch: `READERS` dictionary maps format names to standalone readers accepting `(bytes | Path, read)`; `derive_eric_cycle_membership(..., timeline_path=...)` and `load_ct_town_table(ct_crosswalk_path=...)` inject custom CSVs without mutating module state.
- Fast tests (`tests/test_read.py`, 1,747L, 74 test functions / 91 items; `tests/test_contracts.py`, 104L, 5 test functions / 5 items; `tests/test_eric_membership.py`, 669L, 11 test functions / 38 items; `tests/test_precinct_towns.py`, 765L, 6 test functions / 6 items; `tests/test_notice_reason_shares.py`, 801L, 7 test functions / 7 items; total 103 test functions / 147 parametrized pytest items):
  - `uv run pytest tests/test_read.py tests/test_contracts.py tests/test_eric_membership.py tests/test_precinct_towns.py tests/test_notice_reason_shares.py`
  - `uv run ddk check project.ddk.json`
  - `uv run docspec --limits limits.json test-functions --catalog functions` (requires `docspec` binary).
- Cross-pod check: changes to `read.py:survey_inputs_digest` require running `uv run pytest tests/test_publish.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Format dispatch | One-function-per-format in `READERS` | Monolithic reader switch — couples unrelated formats and hurts isolation | `read.py:READERS` |
| Polite HTTP retries | Per-host locks + `Protego` robots + jittered retries | Unthrottled parallel fetches — triggers portal `429`/`5xx` blocks | `read.py:_SITE_HOST_LOCKS` |
| `eavs` pin retention | Temporary pin to `b670ddbd07` until remaining 1 `functions/` import (`state_survey_ratios`) migrates | Bumping to `7150dac` now — breaks deleted `eavs.state_topic_metrics` | [TRADEOFFS.md](TRADEOFFS.md) §1 · [eavs-upstream.md](eavs-upstream.md) |

## Refactor Backlog

- **God-file seam extraction (`tk` `seicdd-w1e8`):** `read.py` (1,528L) mixes HTTP/robots/R2 mirror fetching, archive streaming, format readers, and privacy guards — apply no-growth ratchet and split along those seams only by coordinating `answers.py:recipe()` and `.github/workflows/survey.yml`.
- **Native-DDK migration (with `expert-eavs-upstream`):** Replace the sole remaining `eavs.*` import in `functions/` (`state_survey_ratios`, `seeufdd-zuxy`; `eric_membership`, `precinct_towns` [`seeufdd-ryit`], and `notice_reason_shares` [`seeufdd-9nd1`] are migrated natively) so `pyproject.toml` can drop the pinned `mikewolfd/eavs_clc` dependency.
- **ERIC timeline unification (with `expert-site`):** Reconcile `functions/eric_membership/eric_membership_timeline.csv` (`MN` `2014-08-01`) vs `site/src/data/eric_membership_timeline.csv` (`MN` `2014-09-01`) once `seeufdd-k5bb` drops `eavs`.
- **Large contract config:** Review `functions/state_survey_ratios/function.json` (712L) for repeated schema blocks if adding new survey metrics.
