# `eavs_clc` Upstream Parity & Native-DDK Migration Brief (`docs/context/eavs-upstream.md`)

- **Owned paths:** Sibling reference repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`, 17 Python files / 1,957 LOC non-venv across `eavs/`, `usda_ers/`, `tests/`, `run_pipeline.py`), `docs/context/eavs-upstream.md`, and cross-pod migration tracking in `dad_data` via `tk` tags `eavs-migration` and `eavs-upstream`
- **Last verified commit:** `e69e15d` (2026-12-27); sibling `eavs_clc` `7150dac`
- **Expert pod:** `expert-eavs-upstream`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md)

## Mental Model

This pod holds a **dual mission**: (1) keep `$HOME/Work/eavs_clc` strictly aligned with upstream `civictechdc/eavs_clc` plus open upstream PRs (zero `dad_data`-only drift), and (2) drive native-DDK migration of every remaining fork dependency inside `dad_data`.
Wave 1 verified `$HOME/Work/eavs_clc` at `HEAD` `7150dac` (merge `3a441c4`): `git status` is clean, `git diff 71a677a 7150dac` is 0 bytes, and all `15/15` `pytest` tests pass (3.51s) — confirming exact parity with upstream + open PRs `#39, #40, #41, #42, #44, #45` (`71a677a`), while `767e2d6`'s USDA/download fixes were reverted by `3a441c4` and remain recoverable.
Meanwhile, `pyproject.toml` still pins `eavs @ mikewolfd/eavs_clc@b670ddbd07` for **five** runtime surfaces: 4 `functions/` imports plus a hidden `resources.files("eavs")` asset fallback in `answers.py:asset_file`.
Because `eavs/io.py`, `eavs/state_topic_metrics.py`, `eavs/policy_survey.py`, and `eavs/assets/{eric_membership_timeline,historical_geo_overrides}.csv` were deleted in `3a441c4`, `dad_data` cannot bump or drop the `eavs` pin until all five migrate natively.
This pod edits only `docs/context/eavs-upstream.md` and local upstream-PR audits/branches in `$HOME/Work/eavs_clc` (never pushing unasked) and routes every `dad_data` code change to its owning pod via `tk`.

## Architecture & Key Anchors

- Five `pyproject.toml` fork-pin runtime blockers (`eavs @ mikewolfd/eavs_clc@b670ddbd07`):
  - `functions/precinct_towns/rules.py:load_ct_town_table` — imports `eavs.fips` (`load_ct_planning_region_map`, `normalize_fips_series`) and deleted `eavs.io` (`clean_opt_str`, `clean_opt_str_scalar`); ~55 LOC + 170L CT town CSV (`expert-ingestion`, `seeufdd-ryit`).
  - `functions/eric_membership/run.py:eric_membership` — imports deleted `eavs.policy_survey.derive_eric_cycle_membership` + deleted `eavs_clc/eavs/assets/eric_membership_timeline.csv` (38L); ~260 LOC (`expert-ingestion`, `seeufdd-v8sa`).
  - `functions/notice_reason_shares/run.py:notice_reason_shares` — imports deleted `eavs.state_topic_metrics.compute_confirmation_notice_reason_shares`; ~270 LOC domain + ~845 LOC shared sentinel/coverage/io core (`expert-ingestion`, `seeufdd-9nd1`).
  - `functions/state_survey_ratios/run.py:KEYS` — imports 7 functions from deleted `eavs.state_topic_metrics` (`compute_uocava_metrics`, `compute_sdr_metrics`, `compute_equipment_and_pollworker_metrics`, `compute_confirmation_notice_state_ratios`, `compute_mail_curing_metrics`, `compute_dropbox_metrics`, `_compute_in_person_turnout`); ~1,520 LOC topic rules + ~177 LOC extra helpers, reuses ERIC derivation (`expert-ingestion`, `seeufdd-zuxy`).
  - `answers.py:asset_file` — hidden `resources.files("eavs")` fallback loading `ct_town_planning_region_fips.csv` (170L) and deleted `historical_geo_overrides.csv` (95L) for `answers/sources.json` (`ct_towns`, `historical_places`; `expert-answers`, `seeufdd-159w`).
- Other legacy `eavs_clc` touchpoints in `dad_data`:
  - `answers/sources.json` & `publish.py:release` — 7 direct `path` survey inputs (`timeseries`, `timeseries_details`, `timeseries_sentinels`, `timeseries_missingness`, `eavs_geo_bridge`, `policy_survey`, `state_rates`; 4 deleted in `3a441c4`), 23 `made_by` inputs (18 in `eavs_clc@652605c`, 5 `"not recorded"`), and carried-over `wording.json` tables (`expert-answers`, `seeufdd-dz38`).
  - `tools/survey_error_evidence/README.md` & `tools/survey_error_evidence/evidence.py:zeros_2006` — references `eavs_clc/eavs/assets/moved_rows.csv` (3,813L), which exists **only** on branch `origin/claude/project-thread-n2zcop` at `76fff60` (`expert-silver-tools`, `seeufdd-so92`).
  - `tools/wait_time_poller/README.md` — references deleted `eavs_clc/companions/shocks_polls/wait_times_ingest.py` (555L at `652605c`; `expert-silver-tools`, `seeufdd-55az`); sibling stale `USER_AGENT` in `site/src/poller.ts:USER_AGENT` (`expert-site`, `seeufdd-ifdw`).
  - Non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata in `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:load_silver_contracts`, 5 `tools/r2_silver_intake/r2_silver_intake/intake/contracts/*.odcs.json`, `tools/nc_mail_arrival/helpers.py:assert_entity_grain_pii_clean`, and `tools/voter_panel_partner_kit/export_partner_churn.py:build_partner_odcs_contract` (`expert-silver-tools`, `seeufdd-9jwt`).
  - Live R2/catalog keys kept stable: `catalog.json` (`ddk-catalogs/eavs-clc/`), `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_CATALOG_DATASET` (`"eavs-clc"`), `tools/r2_silver_intake/r2_silver_intake/cli/_runner_common.py:L2274` (`bucket = "eavs-clc-raw"`), and `site/src/server/catalog.ts:DDK_CATALOG_ID`.
- Verified sibling repo anchors (`$HOME/Work/eavs_clc` at `7150dac`, 17 `.py` / 1,957 LOC non-venv):
  - `$HOME/Work/eavs_clc/eavs/aggregate.py` (256L), `$HOME/Work/eavs_clc/eavs/clean.py` (240L), `$HOME/Work/eavs_clc/eavs/clean_timeseries.py` (213L), `$HOME/Work/eavs_clc/eavs/sentinels.py` (131L), `$HOME/Work/eavs_clc/eavs/fips.py` (97L), `$HOME/Work/eavs_clc/eavs/download.py` (47L), `$HOME/Work/eavs_clc/eavs/config.py` (29L).
  - `$HOME/Work/eavs_clc/usda_ers/clean.py` (181L), `$HOME/Work/eavs_clc/usda_ers/download.py` (54L), `$HOME/Work/eavs_clc/usda_ers/config.py` (31L), `$HOME/Work/eavs_clc/run_pipeline.py` (17L).

## Invariants & Gotchas

- **Zero `dad_data`-only drift in `eavs_clc`:** Reject any commit in `$HOME/Work/eavs_clc` that isn't a minimal upstream PR for `civictechdc/eavs_clc`.
- **Never push upstream or fork PRs without explicit user request.** Keep work in local branches/audits only.
- **Do not break live R2/catalog readers:** Keep `ddk-catalogs/eavs-clc/` (`catalog.json`), `DEFAULT_CATALOG_DATASET = "eavs-clc"`, `eavs-clc-raw`, and `DDK_CATALOG_ID = 'eavs-clc'` intact unless a coordinated dual-publish migration is approved.
- **Do not bump or drop `pyproject.toml`'s `eavs` pin prematurely:** Dropping before all 5 blockers (`seeufdd-ryit`, `seeufdd-v8sa`, `seeufdd-9nd1`, `seeufdd-zuxy`, `seeufdd-159w`) land breaks both `functions/` and `answers.py:asset_file`.
- **Silent CT town-name bug in `precinct_towns`:** `functions/precinct_towns/rules.py:load_ct_town_table` looks for a local `assets/` CSV that is absent, so it silently falls back to `eavs.fips.load_ct_planning_region_map()` with blank `""` town names; vendoring the 170L CSV fixes it.
- **Branch-only `moved_rows.csv` fragility:** `eavs_clc/eavs/assets/moved_rows.csv` (3,813L) is absent from both `7150dac` and `652605c`; it exists only at `76fff60` on `origin/claude/project-thread-n2zcop` and must be vendored before branch cleanup.
- **DocSpec cache invalidation:** Every migrated `functions/*/function.json` must list all imported local Python helper files and vendored CSV assets in `files` so DocSpec and `answers.py:recipe()` hash them.
- **Coordinate via `tk`, never cross-edit:** Route every `dad_data` code edit to its owning pod via `tk` tickets (`eavs-migration` / `eavs-upstream`).

## DI Seams & Test Surface

- Sibling `$HOME/Work/eavs_clc` parity checks (last verified `7150dac`, `15/15` passed in 3.51s):
  - `git -C "$HOME/Work/eavs_clc" status --short` (must be empty)
  - `git -C "$HOME/Work/eavs_clc" diff 71a677a 7150dac` (0 bytes at `7150dac`)
  - `(cd "$HOME/Work/eavs_clc" && .venv/bin/pytest -v)` (`test_aggregate.py`, `test_fips_and_dtypes.py`, `test_pipeline_integration.py`, `test_sentinels_and_schema.py`)
- `dad_data` coupling audit:
  - `git grep -n 'from eavs\|import eavs\|resources.files("eavs")' -- '*.py'` (currently 5 files -> target 0 before `seeufdd-k5bb`)
  - `git grep -n "urn:eavs-clc" -- tools/` (8 files tracked in `seeufdd-9jwt`)

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Upstream-parity split | Reset `eavs_clc` (`3a441c4` / `7150dac`) to upstream + open PRs `#39–#45` (`71a677a`); `767e2d6` USDA/download fixes remain recoverable | Long-lived diverged fork — unreviewable upstream; 0-byte diff vs `71a677a` verified | [TRADEOFFS.md](TRADEOFFS.md) §1 · `seeufdd-9d6m` |
| Live R2 catalog keys | Retain `eavs-clc` R2 prefixes/buckets while decoupling Python/URN code | Premature bucket/pointer rename — breaks `dad.spicygov.ai` & `vote.civictechdc.org` | [TRADEOFFS.md](TRADEOFFS.md) §4 · `seeufdd-9jwt` |
| Modularized native ports | Keep ported `state_topic_metrics` helpers split `<= 1,000`L/file with shared sentinel/coverage core | Verbatim 2,152L monolith paste — violates god-file ratchet and duplicates ~845L across 2 functions | `seeufdd-9nd1` · `seeufdd-zuxy` |

## Refactor Backlog

- **P1 — Unpin `eavs` from `pyproject.toml` (`seeufdd-k5bb`, `expert-ingestion`, linked `seicdd-ud78`):** Gated on 5 P1 blockers (zero dependency cycles):
  - `seeufdd-ryit` (`expert-ingestion`, linked `seicdd-zfqq`): migrate `functions/precinct_towns/rules.py` off `eavs.fips` + deleted `eavs.io` (~55L + 170L CT CSV).
  - `seeufdd-v8sa` (`expert-ingestion`, linked `seicdd-kx4a`): migrate `functions/eric_membership/run.py` off deleted `eavs.policy_survey` (~260L + 38L ERIC CSV).
  - `seeufdd-9nd1` (`expert-ingestion`): migrate `functions/notice_reason_shares/run.py` off deleted `eavs.state_topic_metrics` (~270L + ~845L shared sentinel/coverage core).
  - `seeufdd-zuxy` (`expert-ingestion`, depends on `seeufdd-v8sa`): migrate `functions/state_survey_ratios/run.py` off deleted `eavs.state_topic_metrics` (7 functions, ~1,520L + ~177L helpers, split `<= 1,000`L/file).
  - `seeufdd-159w` (`expert-answers`, linked `seeufdd-ryit`): vendor `ct_town_planning_region_fips.csv` (170L) & `historical_geo_overrides.csv` (95L) into `answers/assets/` and drop `answers.py:asset_file` `resources.files("eavs")` fallback.
- **P2 — Legacy touchpoints & carried-over inputs:**
  - `seeufdd-dz38` (`expert-answers` + `expert-quality-publish`): audit 7 `path` + 23 `made_by` external inputs in `answers/sources.json` (esp. 4 deleted-from-HEAD survey inputs) and carried-over `wording.json` tables.
  - `seeufdd-so92` (`expert-silver-tools` + `expert-quality-publish`): vendor `moved_rows.csv` (3,813L from `76fff60` branch) locally for `tools/survey_error_evidence/`.
  - `seeufdd-55az` (`expert-silver-tools`): decide migration (555L from `652605c`) or retirement of `wait_times_ingest` in `tools/wait_time_poller/README.md`.
- **P3 — Non-live metadata & UA cleanup:**
  - `seeufdd-9jwt` (`expert-silver-tools`): decouple non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata across 8 `tools/` files (keeping live R2 keys untouched).
  - `seeufdd-ifdw` (`expert-site`): update stale `eavs_clc` `USER_AGENT` in `site/src/poller.ts` to match `tools/wait_time_poller/src/index.ts`.
- **P2 (Quarantined) — Upstream PR tracking (`seeufdd-9d6m`, `expert-eavs-upstream`):** Track `civictechdc/eavs_clc` PRs `#39, #40, #41, #42, #44, #45` (`71a677a` == `7150dac`) and evaluate re-proposing `767e2d6` (USDA links / `combined.parquet` / checksum-gated downloads) as a clean standalone upstream PR when requested.
