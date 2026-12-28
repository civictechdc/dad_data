# `eavs_clc` Upstream Parity & Native-DDK Migration Brief (`docs/context/eavs-upstream.md`)

- **Owned paths:** Sibling reference repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`, 17 Python files / 1,957 LOC non-venv across `eavs/`, `usda_ers/`, `tests/`, `run_pipeline.py`), `docs/context/eavs-upstream.md`, and cross-pod migration tracking in `dad_data` via `tk` tags `eavs-migration` and `eavs-upstream`
- **Last verified commit:** `4e3222c` (2026-12-28); sibling `eavs_clc` `7150dac`
- **Expert pod:** `expert-eavs-upstream`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md)

## Mental Model

This pod holds a **dual mission**: (1) keep `$HOME/Work/eavs_clc` strictly aligned with upstream `civictechdc/eavs_clc` plus open upstream PRs (zero `dad_data`-only drift), and (2) drive native-DDK migration of every remaining fork dependency inside `dad_data`.
Wave 4 live verification (2026-12-28) confirmed upstream `civictechdc/eavs_clc` `main` is unchanged at `7c90f64` and all 6 stacked PRs (`#39`..`#42`, `#44`, `#45`; heads `15a5148..71a677a`; `#43` `CLOSED`) remain `OPEN`; local `$HOME/Work/eavs_clc` (`7150dac`) is clean (0-byte diff vs `71a677a`, `15/15` `pytest` in 2.59s), and candidate USDA/download PR `767e2d6` is verified ready (0-conflict `merge-tree` onto `7150dac`, `30/30` `pytest` in 2.48s, `ruff check`/`format` green, zero drift/leaks).
Inside `dad_data`, `eric_membership`, `precinct_towns`, and `notice_reason_shares` all migrated natively (`seeufdd-v8sa`/`seeufdd-ryit`/`seeufdd-9nd1` closed), leaving ONLY **two** runtime blockers before `seeufdd-k5bb` drops `eavs` from `pyproject.toml`: `functions/state_survey_ratios/run.py:4` (`seeufdd-zuxy`, `[in_progress]`) and `answers.py:asset_file` (`answers.py:347`) + `tests/test_known_errors.py:111` (`seeufdd-159w`).
External snapshot/script provenance tickets (`seeufdd-dz38`, `seeufdd-55az`, `seeufdd-so92`) do **not** block dropping the `eavs` Python package pin; Wave 4 mapped all 7 `path`, 23 `made_by`, and 49 carried-over `wording.json` tables plus exact `wait_times_ingest.py` (`652605c`) hashes.
This pod edits only `docs/context/eavs-upstream.md` and local upstream-PR audits/branches in `$HOME/Work/eavs_clc` (never pushing unasked) and routes every `dad_data` code change to its owning pod via `tk`.

## Architecture & Key Anchors

- Two remaining `pyproject.toml` fork-pin runtime blockers (`eavs @ mikewolfd/eavs_clc@b670ddbd07`, byte-identical to installed wheel and `652605c`; `functions/eric_membership/`, `functions/precinct_towns/`, and `functions/notice_reason_shares/` already migrated natively):
  - `functions/state_survey_ratios/run.py:KEYS` (`functions/state_survey_ratios/run.py:4`) — sole remaining `from eavs.*` import in production Python (7 functions from deleted `eavs.state_topic_metrics`); runtime closure ~1,378L topic rules + native `functions/_eavs_core/` + ~15L pure `_is_statewide_uocava_geo` helper (zero CSV/ERIC deps; `expert-ingestion`, `seeufdd-zuxy` `[in_progress]`).
  - `answers.py:asset_file` (`answers.py:343-350`) & `tests/test_known_errors.py:_load_eavs_asset_rows` (`tests/test_known_errors.py:111`) — hidden `resources.files("eavs")` asset loaders reading 3-col `ct_town_planning_region_fips.csv` (170L, `fb9fe5fd...`) and deleted `historical_geo_overrides.csv` (95L, `5cd2a489...`) for `answers/sources.json:554-571` (`ct_towns`, `historical_places`; `expert-quality-publish` vendoring CSVs + `expert-answers` dropping fallback, `seeufdd-159w`).
  - Temporary `pytest.importorskip("eavs")` parity blocks removable in `seeufdd-k5bb`: `tests/test_eric_membership.py:126-127`, `tests/test_precinct_towns.py:82-84`, `tests/test_notice_reason_shares.py:330-333`.
- Non-blocking legacy `eavs_clc` touchpoints in `dad_data` (do NOT block `seeufdd-k5bb`):
  - `answers/sources.json` & `publish.py:release` — 7 direct `path` survey inputs (3 still built by `7150dac`: `timeseries`, `timeseries_details`, `state_rates`; 4 deleted in `3a441c4`: `timeseries_sentinels` [6 tables], `eavs_geo_bridge` [5 tables], `timeseries_missingness` [1 table], `policy_survey` [1 table, already falls back to native `eric_membership`]), 23 `made_by` inputs (18 in `eavs_clc@652605c`, 5 `"not recorded"`; `north_carolina_mail_ballots` already migrated to `tools/nc_mail_arrival/reingest_nc_mail_dates.py`), and 49 carried-over `wording.json` tables without local `answers/` or `sources/` contracts (`expert-answers`, `seeufdd-dz38`).
  - `tools/survey_error_evidence/README.md` & `tools/survey_error_evidence/evidence.py:moved_rows` (`tools/survey_error_evidence/evidence.py:568`) — references `eavs_clc/eavs/assets/moved_rows.csv` (3,813L, 503,524B, SHA-256 `2b8a8c56...`), which exists **only** on `origin/claude/project-thread-n2zcop` at `76fff60` (`expert-silver-tools`, `seeufdd-so92` `[in_progress]`).
  - `tools/wait_time_poller/README.md` — references deleted `eavs_clc/companions/shocks_polls/wait_times_ingest.py` (`555`L, `23,993`B, SHA-256 `d669e84a...` + `431`L test `0d0e17de...` at `652605c`; feeds `answers/tables/live_wait_times.sql`; `expert-silver-tools`, `seeufdd-55az`); sibling stale `USER_AGENT` in `site/src/poller.ts:USER_AGENT` (`expert-site`, `seeufdd-ifdw`).
  - Non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata in `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:load_silver_contracts`, 5 `tools/r2_silver_intake/r2_silver_intake/intake/contracts/*.odcs.json`, `tools/nc_mail_arrival/helpers.py:assert_entity_grain_pii_clean`, and `tools/voter_panel_partner_kit/export_partner_churn.py:build_partner_odcs_contract` (`expert-silver-tools`, `seeufdd-9jwt`).
  - Live R2/catalog keys kept stable: `catalog.json` (`ddk-catalogs/eavs-clc/`), `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_CATALOG_DATASET` (`"eavs-clc"`), `tools/r2_silver_intake/r2_silver_intake/cli/_runner_common.py:L2274` (`bucket = "eavs-clc-raw"`), and `site/src/server/catalog.ts:DDK_CATALOG_ID` (dual-URN note in `dd-7dp2`).
- Verified sibling repo anchors (`$HOME/Work/eavs_clc` at `7150dac`, 17 `.py` / 1,957 LOC non-venv; `LICENSES/eavs_clc-MIT.txt` matches upstream `LICENSE` byte-for-byte, `21`L / `1,070`B, SHA-256 `2e4ac217...`):
  - `$HOME/Work/eavs_clc/eavs/aggregate.py` (256L), `$HOME/Work/eavs_clc/eavs/clean.py` (240L), `$HOME/Work/eavs_clc/eavs/clean_timeseries.py` (213L), `$HOME/Work/eavs_clc/eavs/sentinels.py` (131L), `$HOME/Work/eavs_clc/eavs/fips.py` (97L), `$HOME/Work/eavs_clc/eavs/download.py` (47L), `$HOME/Work/eavs_clc/eavs/config.py` (29L).
  - `$HOME/Work/eavs_clc/usda_ers/clean.py` (181L), `$HOME/Work/eavs_clc/usda_ers/download.py` (54L), `$HOME/Work/eavs_clc/usda_ers/config.py` (31L), `$HOME/Work/eavs_clc/run_pipeline.py` (17L).

## Invariants & Gotchas

- **Zero `dad_data`-only drift in `eavs_clc`:** Reject any commit in `$HOME/Work/eavs_clc` that isn't a minimal upstream PR for `civictechdc/eavs_clc`; never push upstream or fork PRs without explicit user request.
- **Do not break live R2/catalog readers:** Keep `ddk-catalogs/eavs-clc/` (`catalog.json`), `DEFAULT_CATALOG_DATASET = "eavs-clc"`, `eavs-clc-raw`, and `DDK_CATALOG_ID = 'eavs-clc'` intact unless a coordinated dual-publish migration is approved.
- **Do not bump or drop `pyproject.toml`'s `eavs` pin prematurely:** Dropping before the final 2 blockers (`seeufdd-zuxy`, `seeufdd-159w` incl. `tests/test_known_errors.py:111`) land breaks `functions/state_survey_ratios/run.py`, `answers.py:asset_file`, and `tests/test_known_errors.py`.
- **2-column vs 3-column CT CSV trap (`b670ddbd07` != `7150dac`):** `$HOME/Work/eavs_clc` `HEAD` (`7150dac`) ships a **2-column** `ct_town_planning_region_fips.csv` (`2,913`B, SHA-256 `d3429510...`, no `town_name`). Extracting from `7150dac` breaks `answers/sources.json:554-560`; ALWAYS extract the 3-column CSV from `b670ddbd07` (`5,361`B, 170L, SHA-256 `fb9fe5fd...`).
- **Zero-CSV simplification proven for `state_survey_ratios` (`seeufdd-zuxy`):** Exhaustive probe (`5,800` combinations across all 56 `EAVS_STATE_ABBRS` + all 94 `historical_geo_overrides.csv` rows) proved `_uocava_statewide_unit_exempt_mask`'s `classify_geo_resolution(code, st, jn) in {"statewide", "territory_statewide"}` (gated by `UOCAVA*` name) equals a 15L pure helper (territory check + 7 `PLACE_TO_COUNTY_FIPS` exclusions + AK/statewide-FIPS digit rule), and `compute_confirmation_notice_state_ratios` passes `include_eric=False` — saving ~680L and avoiding CSV/ERIC coupling.
- **Safe `answers/assets/` vendoring (`seeufdd-159w`):** `answers.py:recipe` (`answers.py:705-727`) auto-hashes every file in `answers/assets/`, while `site/package.json:10` copies only an explicit 4-file allowlist, so vendoring the two CSVs does not pollute `site/dist/data/`; update `tests/test_known_errors.py:111` alongside `answers.py:347`.
- **Branch-only `moved_rows.csv` fragility & blank-ID rows (`76fff60`):** `eavs_clc/eavs/assets/moved_rows.csv` (3,813L, `2b8a8c56...`) exists only on `origin/claude/project-thread-n2zcop` (`76fff60`) and must be vendored before branch cleanup; 7 of 3,812 rows legitimately have blank `eavs_row_id` (38 blank `numbers_are_on`, 664 duplicate `eavs_row_id` keys), handled via `keep_default_na=False` in `tools/survey_error_evidence/evidence.py:moved_rows`.
- **DocSpec cache invalidation & MIT attribution:** List every imported local helper module and vendored CSV in `functions/*/function.json` `files` so DocSpec and `answers.py:recipe()` hash them; keep `LICENSES/eavs_clc-MIT.txt` intact (`SHA-256 2e4ac217...`, MIT -> AGPL-3.0-only / CC BY 4.0 compatible) and cite `eavs_clc@b670ddbd07` (or `76fff60`/`652605c`) in ported docstrings/notes.

## DI Seams & Test Surface

- Live upstream & sibling `$HOME/Work/eavs_clc` parity checks (last verified `2026-12-28` at `7150dac`, `15/15` passed in 2.59s; `767e2d6` detached check `30/30` passed in 2.48s):
  - `gh pr list --repo civictechdc/eavs_clc --state all --limit 15` (confirm `#39..#42`, `#44`, `#45` state vs `71a677a`)
  - `git -C "$HOME/Work/eavs_clc" status --short` (must be empty) && `git -C "$HOME/Work/eavs_clc" diff 71a677a 7150dac` (0 bytes)
  - `(cd "$HOME/Work/eavs_clc" && .venv/bin/pytest -v)` (`test_aggregate.py`, `test_fips_and_dtypes.py`, `test_pipeline_integration.py`, `test_sentinels_and_schema.py`)
- `dad_data` coupling audit:
  - `git grep -n 'from eavs\|import eavs\|resources.files("eavs")' -- '*.py'` (currently 3 files: `functions/state_survey_ratios/run.py:4`, `answers.py:347`, `tests/test_known_errors.py:111` -> target 0 before `seeufdd-k5bb`)
  - `git grep -n "urn:eavs-clc" -- tools/` (8 files tracked in `seeufdd-9jwt`)

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Upstream-parity split | Reset `eavs_clc` (`3a441c4` / `7150dac`) to upstream + open PRs `#39–#45` (`71a677a`); `767e2d6` verified ready as standalone stacked PR #46 when requested | Long-lived diverged fork — unreviewable upstream; 0-byte diff vs `71a677a` & 0-conflict `767e2d6` `merge-tree` verified | [TRADEOFFS.md](TRADEOFFS.md) §1 · `seeufdd-9d6m` |
| Live R2 catalog keys | Retain `eavs-clc` R2 prefixes/buckets while decoupling Python/URN code | Premature bucket/pointer rename — breaks `dad.spicygov.ai` & `vote.civictechdc.org` | [TRADEOFFS.md](TRADEOFFS.md) §4 · `seeufdd-9jwt` · `dd-7dp2` |
| Minimal native `state_survey_ratios` | Reuse `functions/_eavs_core/` + 15L pure `_is_statewide_uocava_geo`, split `<= 1,000`L/file, omit dead ERIC branch & full `fips` override loader | Verbatim 2,152L monolith paste + ~680L dead ERIC/override closure — violates god-file ratchet and adds unneeded CSV coupling | `seeufdd-9nd1` · `seeufdd-zuxy` |

## Refactor Backlog

- **P1 — Unpin `eavs` from `pyproject.toml` (`seeufdd-k5bb`, `expert-ingestion`):** Gated on ONLY **2** remaining P1 blockers (`seeufdd-v8sa`, `seeufdd-ryit`, and `seeufdd-9nd1` all closed!):
  - `seeufdd-zuxy` `[in_progress]` (`expert-ingestion`): migrate `functions/state_survey_ratios/run.py` off deleted `eavs.state_topic_metrics` (~1,378L runtime closure + `functions/_eavs_core/` + 15L pure `_is_statewide_uocava_geo`, split `<= 1,000`L/file, zero CSV/ERIC deps).
  - `seeufdd-159w` (`expert-quality-publish` vendoring CSVs in Wave 4 + `expert-answers` dropping fallback): vendor 3-col CT CSV (`170`L, `fb9fe5fd...`) & `historical_geo_overrides.csv` (`95`L, `5cd2a489...`) into `answers/assets/`, drop `answers.py:347` `resources.files("eavs")` fallback, and switch `tests/test_known_errors.py:111` to local `answers/assets/`.
- **P2 — Non-blocking legacy touchpoints & carried-over inputs:**
  - `seeufdd-so92` `[in_progress]` (`expert-silver-tools`): vendor `moved_rows.csv` (`3,813`L, `2b8a8c56...` from `76fff60` branch) locally for `tools/survey_error_evidence/`.
  - `seeufdd-dz38` (`expert-answers` + `expert-quality-publish`): classify 7 `path` (4 deleted from `7150dac`), 23 `made_by` (`north_carolina_mail_ballots` already native in `tools/nc_mail_arrival/`), and 49 carried-over `wording.json` tables.
  - `seeufdd-55az` (`expert-silver-tools`): decide migration (`555`L `d669e84a...` + `431`L test `0d0e17de...` at `652605c`) or retirement of `wait_times_ingest` in `tools/wait_time_poller/README.md`.
- **P3 — Non-live metadata, catalog URN & UA cleanup:**
  - `seeufdd-9jwt` (`expert-silver-tools`): decouple non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata across 8 `tools/` files (keeping live R2 keys untouched).
  - `seeufdd-ifdw` (`expert-site`): update stale `eavs_clc` `USER_AGENT` in `site/src/poller.ts` to match `tools/wait_time_poller/src/index.ts`.
  - `dd-7dp2` (`expert-quality-publish` + `expert-ingestion`): document or align `project.ddk.json` `urn:dad-data:catalog` vs live `urn:eavs-clc:catalog`.
- **P2 (Quarantined) — Upstream PR tracking (`seeufdd-9d6m`, `expert-eavs-upstream`):** Track `civictechdc/eavs_clc` PRs `#39, #40, #41, #42, #44, #45` (`71a677a` == `7150dac`, all unchanged `OPEN` as of 2026-12-28); `767e2d6` (USDA links / `combined.parquet` / checksum-gated downloads / 2025 ERSCT) verified ready for stacked PR `#46` when requested.
