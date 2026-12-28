# `eavs_clc` Upstream Parity & Native-DDK Migration Brief (`docs/context/eavs-upstream.md`)

- **Owned paths:** Sibling reference repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`, 17 Python files / 1,957 LOC non-venv across `eavs/`, `usda_ers/`, `tests/`, `run_pipeline.py`), `docs/context/eavs-upstream.md`, and cross-pod migration tracking in `dad_data` via `tk` tags `eavs-migration` and `eavs-upstream`
- **Last verified commit:** `233a1ba` (2026-12-28); sibling `eavs_clc` `7150dac`
- **Expert pod:** `expert-eavs-upstream`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [answers.md](answers.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md)

## Mental Model

This pod holds a **dual mission**: (1) keep `$HOME/Work/eavs_clc` strictly aligned with upstream `civictechdc/eavs_clc` plus open upstream PRs (zero `dad_data`-only drift), and (2) drive native-DDK migration of every remaining fork dependency inside `dad_data`.
Wave 5 live verification (2026-12-28) confirmed upstream `civictechdc/eavs_clc` `main` is unchanged at `7c90f64` and all 6 stacked PRs (`#39`..`#42`, `#44`, `#45`; heads `15a5148..71a677a`; `#43` `CLOSED`) remain `OPEN`; local `$HOME/Work/eavs_clc` (`7150dac`) is clean (0-byte diff vs `71a677a`, `15/15` `pytest`), and candidate USDA/download PR `767e2d6` remains ready (0-conflict `merge-tree`, `30/30` `pytest`, `ruff` green).
Inside `dad_data` at `233a1ba`, all 4 `functions/` migrations (`seeufdd-v8sa`, `seeufdd-ryit`, `seeufdd-9nd1`, `seeufdd-zuxy`), `tools/survey_error_evidence/moved_rows.csv` (`seeufdd-so92`), `segewfdd-f90l`, and both `answers/assets/` geo CSVs have landed — leaving **ZERO** `from eavs` / `import eavs` imports anywhere in `*.py`.
ONLY **one** P1 blocker remains before `seeufdd-k5bb` drops `eavs` from `pyproject.toml` and `uv.lock`: `seeufdd-159w`, now reduced to removing the dead `resources.files("eavs")` fallback in `answers.py:346-347` (`answers.py:29`) and `_load_eavs_asset_rows` in `tests/test_known_errors.py:110-112` (`:253-254`, `:369-370`), plus pruning 4 `pytest.importorskip("eavs...")` parity tests in `seeufdd-k5bb`.
This pod edits only `docs/context/eavs-upstream.md` and local upstream-PR audits/branches in `$HOME/Work/eavs_clc` (never pushing unasked) and routes every `dad_data` code change to its owning pod via `tk`.

## Architecture & Key Anchors

- Sole remaining `pyproject.toml` fork-pin blocker (`eavs @ mikewolfd/eavs_clc@b670ddbd07`, 0 `from eavs` / `import eavs` left in `*.py`):
  - `answers.py:asset_file` (`answers.py:343-350`; dead fallback at `answers.py:346-347`, unused `importlib.resources` at `answers.py:29`) & `tests/test_known_errors.py:_load_eavs_asset_rows` (`tests/test_known_errors.py:110-112`, called at `tests/test_known_errors.py:253-254` and `tests/test_known_errors.py:369-370`) — both CSVs are already vendored byte-identically at `answers/assets/ct_town_planning_region_fips.csv` (`170`L, `5,361`B, `fb9fe5fd...`) and `answers/assets/historical_geo_overrides.csv` (`95`L, `11,925`B, `5cd2a489...`); all 6/6 `answers/sources.json` `"asset"` entries exist locally (`expert-answers`, `seeufdd-159w`).
  - Four temporary `pytest.importorskip("eavs...")` parity tests removable in `seeufdd-k5bb`: `tests/test_eric_membership.py:125-127`, `tests/test_precinct_towns.py:81-84`, `tests/test_notice_reason_shares.py:329-333`, and `tests/test_state_survey_ratios.py:459-461`.
- Completed native migrations (Wave 2–4, closed): `functions/eric_membership/rules.py` (`seeufdd-v8sa`), `functions/precinct_towns/rules.py` (`seeufdd-ryit`), `functions/notice_reason_shares/run.py` (`seeufdd-9nd1`), `functions/state_survey_ratios/run.py` (`seeufdd-zuxy`), `tools/survey_error_evidence/moved_rows.csv` (`3,813`L, `503,524`B, `2b8a8c56...` from `76fff60`, `seeufdd-so92`), and `sources/law_in_force_events.json` + `sources/purcell_litigation_cases.json` (`segewfdd-f90l`).
- Non-blocking legacy `eavs_clc` touchpoints in `dad_data` (do NOT block `seeufdd-k5bb`):
  - `answers/sources.json` & `publish.py:release` — 7 direct `path` survey inputs (3 still built by `7150dac`: `timeseries`, `timeseries_details`, `state_rates`; 4 deleted in `3a441c4`: `timeseries_sentinels` [6 tables], `eavs_geo_bridge` [5 tables], `timeseries_missingness` [1 table], `policy_survey` [1 table, already falls back to native `eric_membership`]), 23 `made_by` inputs (18 in `eavs_clc@652605c`, 5 `"not recorded"`; `north_carolina_mail_ballots` already migrated to `tools/nc_mail_arrival/reingest_nc_mail_dates.py`), and `49` carried-over `wording.json` tables (`98` total: `36` in `answers/tables/`, `13` in `sources/`, `49` without local contracts; `expert-answers`, `seeufdd-dz38`).
  - `tools/wait_time_poller/README.md` — references deleted `eavs_clc/companions/shocks_polls/wait_times_ingest.py` (`555`L, `23,993`B, SHA-256 `d669e84a...` + `431`L test `0d0e17de...` at `652605c`; feeds `answers/tables/live_wait_times.sql`; `expert-silver-tools`, `seeufdd-55az`); sibling stale `USER_AGENT` in `site/src/poller.ts:USER_AGENT` (`site/src/poller.ts:25` vs canonical `tools/wait_time_poller/src/http.ts:USER_AGENT`; `expert-site`, `seeufdd-ifdw`).
  - Non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata in `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:load_silver_contracts`, 5 `tools/r2_silver_intake/r2_silver_intake/intake/contracts/*.odcs.json`, `tools/nc_mail_arrival/helpers.py:assert_entity_grain_pii_clean`, and `tools/voter_panel_partner_kit/export_partner_churn.py:build_partner_odcs_contract` (`expert-silver-tools`, `seeufdd-9jwt`).
  - Live R2/catalog keys kept stable: `catalog.json` (`ddk-catalogs/eavs-clc/`), `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_CATALOG_DATASET` (`"eavs-clc"`), `tools/r2_silver_intake/r2_silver_intake/cli/_runner_common.py:L2274` (`bucket = "eavs-clc-raw"`), and `site/src/server/catalog.ts:DDK_CATALOG_ID` (dual-URN note in `dd-7dp2`).
- Verified sibling repo anchors (`$HOME/Work/eavs_clc` at `7150dac`, 17 `.py` / 1,957 LOC non-venv; `LICENSES/eavs_clc-MIT.txt` matches upstream `LICENSE` byte-for-byte, `21`L / `1,070`B, SHA-256 `2e4ac217...`):
  - `$HOME/Work/eavs_clc/eavs/aggregate.py` (256L), `$HOME/Work/eavs_clc/eavs/clean.py` (240L), `$HOME/Work/eavs_clc/eavs/clean_timeseries.py` (213L), `$HOME/Work/eavs_clc/eavs/sentinels.py` (131L), `$HOME/Work/eavs_clc/eavs/fips.py` (97L), `$HOME/Work/eavs_clc/eavs/download.py` (47L), `$HOME/Work/eavs_clc/eavs/config.py` (29L).
  - `$HOME/Work/eavs_clc/usda_ers/clean.py` (181L), `$HOME/Work/eavs_clc/usda_ers/download.py` (54L), `$HOME/Work/eavs_clc/usda_ers/config.py` (31L), `$HOME/Work/eavs_clc/run_pipeline.py` (17L).

## Invariants & Gotchas

- **Zero `dad_data`-only drift in `eavs_clc`:** Reject any commit in `$HOME/Work/eavs_clc` that isn't a minimal upstream PR for `civictechdc/eavs_clc`; never push upstream or fork PRs without explicit user request.
- **Do not break live R2/catalog readers:** Keep `ddk-catalogs/eavs-clc/` (`catalog.json`), `DEFAULT_CATALOG_DATASET = "eavs-clc"`, `eavs-clc-raw`, and `DDK_CATALOG_ID = 'eavs-clc'` intact unless a coordinated dual-publish migration is approved.
- **Do not drop `pyproject.toml`'s `eavs` pin before `seeufdd-159w`:** Dropping `eavs` while `tests/test_known_errors.py:111` still calls `resources.files("eavs")` breaks `tests/test_known_errors.py` (and leaves dead `answers.py:347` fallback); clear `seeufdd-159w` first, then run `seeufdd-k5bb`.
- **2-column vs 3-column CT CSV trap (`b670ddbd07` != `7150dac`):** `$HOME/Work/eavs_clc` `HEAD` (`7150dac`) ships a **2-column** `ct_town_planning_region_fips.csv` (`2,913`B, SHA-256 `d3429510...`, no `town_name`); keep the vendored 3-column `b670ddbd07` copy (`5,361`B, 170L, SHA-256 `fb9fe5fd...`) in `answers/assets/ct_town_planning_region_fips.csv` (currently mirrored byte-identically in `functions/precinct_towns/assets/ct_town_planning_region_fips.csv`).
- **Safe `answers/assets/` vendoring (`seeufdd-159w`):** `answers.py:recipe` (`answers.py:705-727`) auto-hashes every file in `answers/assets/`, while `site/package.json:10` copies only an explicit 4-file allowlist, so the two vendored CSVs do not pollute `site/dist/data/`.
- **DocSpec cache invalidation & MIT attribution:** Keep every imported local helper module and vendored CSV listed in `functions/*/function.json` `files` so DocSpec and `answers.py:recipe()` hash them; keep `LICENSES/eavs_clc-MIT.txt` intact (`SHA-256 2e4ac217...`, MIT -> AGPL-3.0-only / CC BY 4.0 compatible) and cite `eavs_clc@b670ddbd07` (or `76fff60`/`652605c`) in ported docstrings/notes.

## DI Seams & Test Surface

- Live upstream & sibling `$HOME/Work/eavs_clc` parity checks (last verified `2026-12-28` at `7150dac`, `15/15` passed; `767e2d6` detached check `30/30` passed):
  - `gh pr list --repo civictechdc/eavs_clc --state all --limit 15` (confirm `#39..#42`, `#44`, `#45` state vs `71a677a`)
  - `git -C "$HOME/Work/eavs_clc" status --short` (must be empty) && `git -C "$HOME/Work/eavs_clc" diff 71a677a 7150dac` (0 bytes)
  - `(cd "$HOME/Work/eavs_clc" && .venv/bin/pytest -v)` (`test_aggregate.py`, `test_fips_and_dtypes.py`, `test_pipeline_integration.py`, `test_sentinels_and_schema.py`)
- `dad_data` coupling audit:
  - `git grep -n 'from eavs\|import eavs\|resources.files("eavs")' -- '*.py'` (currently ONLY 2 files: `answers.py:347` and `tests/test_known_errors.py:111`, plus 4 `pytest.importorskip("eavs...")` parity tests -> target 0 before `seeufdd-k5bb`)
  - `git grep -n "urn:eavs-clc" -- tools/` (8 files tracked in `seeufdd-9jwt`)

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Upstream-parity split | Reset `eavs_clc` (`3a441c4` / `7150dac`) to upstream + open PRs `#39–#45` (`71a677a`); `767e2d6` verified ready as standalone stacked PR #46 when requested | Long-lived diverged fork — unreviewable upstream; 0-byte diff vs `71a677a` & 0-conflict `767e2d6` `merge-tree` verified | [TRADEOFFS.md](TRADEOFFS.md) §1 · `seeufdd-9d6m` |
| Live R2 catalog keys | Retain `eavs-clc` R2 prefixes/buckets while decoupling Python/URN code | Premature bucket/pointer rename — breaks `dad.spicygov.ai` & `vote.civictechdc.org` | [TRADEOFFS.md](TRADEOFFS.md) §4 · `seeufdd-9jwt` · `dd-7dp2` |
| Modularized native `functions/` ports | Migrated all 4 `functions/` natively via `functions/_eavs_core/` + per-function modules `<= 1,000`L/file | Verbatim 2,152L monolith paste — violated god-file ratchet and added unneeded CSV/ERIC coupling | `seeufdd-9nd1` · `seeufdd-zuxy` |

## Refactor Backlog

- **P1 — Unpin `eavs` from `pyproject.toml` (`seeufdd-k5bb`, `expert-ingestion`):** Gated on ONLY **1** remaining P1 blocker (`seeufdd-v8sa`, `seeufdd-ryit`, `seeufdd-9nd1`, `seeufdd-zuxy`, `seeufdd-so92`, and `segewfdd-f90l` all closed!):
  - `seeufdd-159w` (`expert-answers`, CSVs already vendored in `answers/assets/`): drop `answers.py:29,346-347` `resources.files("eavs")` fallback, switch `tests/test_known_errors.py:4,110-112,253-254,369-370` to local `answers/assets/`, and add local-load + `FileNotFoundError` tests in `tests/test_answers.py`.
  - Then execute `seeufdd-k5bb`: remove `eavs` from `pyproject.toml` + `uv.lock`, prune the 4 temporary `pytest.importorskip("eavs...")` parity tests (`test_eric_membership`, `test_precinct_towns`, `test_notice_reason_shares`, `test_state_survey_ratios`), and optionally unify duplicate `ct_town_planning_region_fips.csv`.
- **P2 — Non-blocking legacy touchpoints & carried-over inputs:**
  - `seeufdd-dz38` (`expert-answers` + `expert-quality-publish`): classify 7 `path` (4 deleted from `7150dac`), 23 `made_by` (`north_carolina_mail_ballots` already native in `tools/nc_mail_arrival/`), and 49 carried-over `wording.json` tables.
  - `seeufdd-55az` (`expert-silver-tools`): decide migration (`555`L `d669e84a...` + `431`L test `0d0e17de...` at `652605c`) or retirement of `wait_times_ingest` in `tools/wait_time_poller/README.md`.
- **P3 — Non-live metadata, catalog URN & UA cleanup:**
  - `seeufdd-9jwt` (`expert-silver-tools`): decouple non-live `urn:eavs-clc:*` / `"eavs_clc"` metadata across 8 `tools/` files (keeping live R2 keys untouched).
  - `seeufdd-ifdw` (`expert-site`): update stale `eavs_clc` `USER_AGENT` in `site/src/poller.ts:25` to match `tools/wait_time_poller/src/http.ts:20`.
  - `dd-7dp2` (`expert-quality-publish` + `expert-ingestion`): document or align `project.ddk.json` `urn:dad-data:catalog` vs live `urn:eavs-clc:catalog`.
- **P2 (Quarantined) — Upstream PR tracking (`seeufdd-9d6m`, `expert-eavs-upstream`):** Track `civictechdc/eavs_clc` PRs `#39, #40, #41, #42, #44, #45` (`71a677a` == `7150dac`, all unchanged `OPEN` as of 2026-12-28); `767e2d6` (USDA links / `combined.parquet` / checksum-gated downloads / 2025 ERSCT) verified ready for stacked PR `#46` when requested.
