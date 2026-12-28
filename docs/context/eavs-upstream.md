# `eavs_clc` Upstream Parity & Native-DDK Migration Brief (`docs/context/eavs-upstream.md`)

- **Owned paths:** Sibling reference repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`, 17 Python files / 1,959 LOC non-venv across `eavs/`, `usda_ers/`, `tests/`, `run_pipeline.py`) + cross-pod migration tracking in `dad_data` via `tk` tags `eavs-migration` and `eavs-upstream`
- **Last verified commit:** `8fceea0` (2026-12-27); sibling `eavs_clc` `7150dac`
- **Expert pod:** `expert-eavs-upstream`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [ingestion.md](ingestion.md) · [tools.md](tools.md)

## Mental Model

This pod has a **dual mission**: (1) keep `$HOME/Work/eavs_clc` strictly aligned with upstream `civictechdc/eavs_clc` plus open upstream PRs (zero `dad_data`-only drift), and (2) drive native-DDK migration of every remaining custom fork dependency inside `dad_data`.
At `eavs_clc` `7150dac` (via merge `3a441c4`), `git diff 71a677a 7150dac` is empty — the sibling repo equals upstream + open PRs `#39, #40, #41, #42, #44, #45` (commit `71a677a`), while `767e2d6`'s USDA link / `combined.parquet` fixes were **reverted** by `3a441c4` (recoverable from `767e2d6` / `652605c`).
Meanwhile, `dad_data`'s `pyproject.toml` still pins an older fork commit (`mikewolfd/eavs_clc@b670ddbd07`) solely to satisfy 4 `functions/` imports.
Critically, **`eavs/io.py` was already deleted in `eavs_clc` `3a441c4`** (along with `state_topic_metrics.py` and `policy_survey.py`), so `dad_data` cannot bump to current `eavs_clc` HEAD until those 4 imports move natively into `dad_data`.
This pod edits `docs/context/eavs-upstream.md` and upstream-PR branches/audits in `$HOME/Work/eavs_clc` (never pushing without explicit user request) and coordinates `dad_data` code migrations exclusively via `tk` tickets with owning pods.

## Architecture & Key Anchors

- Remaining `pyproject.toml` fork dependencies inside `dad_data` (pin `eavs @ mikewolfd/eavs_clc@b670ddbd07`):
  - `functions/notice_reason_shares/run.py:notice_reason_shares` — imports `eavs.state_topic_metrics.compute_confirmation_notice_reason_shares` (migrate to `expert-ingestion`).
  - `functions/state_survey_ratios/run.py:KEYS` — imports 7 functions from `eavs.state_topic_metrics` (migrate to `expert-ingestion`).
  - `functions/precinct_towns/rules.py:load_ct_town_table` — imports `eavs.fips` and deleted `eavs.io` (`clean_opt_str`, `clean_opt_str_scalar`) (migrate to `expert-ingestion`).
  - `functions/eric_membership/run.py:eric_membership` — imports `eavs.policy_survey.derive_eric_cycle_membership` (migrate to `expert-ingestion`).
- Other legacy `eavs_clc` touchpoints in `dad_data`:
  - Carried-over catalog survey tables built outside `dad_data` (`README.md`, publish section).
  - `tools/survey_error_evidence/README.md` reference to `eavs/assets/moved_rows.csv` at `76fff60` (coordinate with `expert-silver-tools`).
  - `tools/wait_time_poller/README.md` reference to unmigrated `companions/shocks_polls/wait_times_ingest.py` (archived in `eavs_clc` history `652605c`).
  - `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_CATALOG_DATASET` (`"eavs-clc"`), `bucket = "eavs-clc-raw"` (`_runner_common.py`), and `urn:eavs-clc:*` identifiers in `silver_odcs_gate.py`, 5 `*.odcs.json` contracts, `nc_mail_arrival/helpers.py`, and `voter_panel_partner_kit/export_partner_churn.py`.
- External sibling repo anchors (`$HOME/Work/eavs_clc`):
  - `$HOME/Work/eavs_clc/eavs/aggregate.py` — upstream aggregation.
  - `$HOME/Work/eavs_clc/eavs/clean.py` & `$HOME/Work/eavs_clc/eavs/clean_timeseries.py` — upstream cleaning.
  - `$HOME/Work/eavs_clc/eavs/fips.py` — still present upstream (unlike deleted `io.py`, `state_topic_metrics.py`, `policy_survey.py`).
  - `$HOME/Work/eavs_clc/eavs/sentinels.py`, `$HOME/Work/eavs_clc/eavs/download.py`, `$HOME/Work/eavs_clc/eavs/config.py`.
  - `$HOME/Work/eavs_clc/usda_ers/clean.py` — `767e2d6`'s USDA link / `combined.parquet` fixes were reverted by `3a441c4` (`git diff 71a677a 7150dac` is empty), and remain recoverable from `767e2d6` / `652605c` as a separate upstream PR if desired.

## Invariants & Gotchas

- **Zero `dad_data`-only drift in `eavs_clc`:** Reject any commit in `$HOME/Work/eavs_clc` that isn't an upstream-worthy PR for `civictechdc/eavs_clc`.
- **Never push upstream or fork PRs without explicit user request.** Prepare clean local branches/audits only.
- **Do not break live R2/catalog readers:** Keep `ddk-catalogs/eavs-clc/` paths (`catalog.json`), `DEFAULT_CATALOG_DATASET = "eavs-clc"`, and `eavs-clc-raw` bucket defaults intact unless an explicit dual-publish migration is approved.
- **Do not bump `pyproject.toml`'s `eavs` pin prematurely:** Bumping to `7150dac` breaks all 4 `functions/` imports immediately because `io.py`, `state_topic_metrics.py`, and `policy_survey.py` no longer exist in `eavs_clc` HEAD.
- **Pre-migration source preservation:** Any code needed from deleted modules (`wait_times_ingest.py`, `moved_rows.csv`, deleted `eavs.*` helpers) is recoverable from `eavs_clc` commit `652605c` (or `b670ddbd07` / `76fff60`).
- **Coordinate via `tk`, never cross-edit:** File `eavs-migration` / `eavs-upstream` tickets for `expert-ingestion`, `expert-answers`, or `expert-silver-tools` rather than editing `dad_data` production files directly.

## DI Seams & Test Surface

- Sibling `eavs_clc` verification (run inside `$HOME/Work/eavs_clc`):
  - `git -C "$HOME/Work/eavs_clc" log --oneline -n 10`
  - `git -C "$HOME/Work/eavs_clc" diff --stat 3a441c4..HEAD`
  - `pytest` inside `$HOME/Work/eavs_clc` (`test_aggregate.py`, `test_fips_and_dtypes.py`, `test_pipeline_integration.py`, `test_sentinels_and_schema.py`).
- `dad_data` coupling audit:
  - `grep -rn "from eavs\." functions/` — should shrink from 4 files to 0 as migration completes.
  - `grep -rn "urn:eavs-clc" tools/` — track non-live-bucket URN cleanup separately from R2 keys.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Upstream-parity split | Reset `eavs_clc` (`3a441c4` / `7150dac`) to upstream + open PRs `#39–#45` (commit `71a677a`) | Long-lived diverged monorepo fork — hard for upstream maintainers to review; `767e2d6`'s USDA fixes remain recoverable from `767e2d6` / `652605c` | `git diff 71a677a 7150dac` empty · [TRADEOFFS.md](TRADEOFFS.md) §1 |
| Live R2 catalog keys | Retain `eavs-clc` R2 prefixes/buckets while decoupling Python/URN code | Premature bucket/pointer rename — breaks `dad.spicygov.ai` & `vote.civictechdc.org` readers | [TRADEOFFS.md](TRADEOFFS.md) §4 |

## Refactor Backlog

- **P1 — Migrate 4 `functions/` imports off `eavs` pin (`eavs-migration`):** Coordinate with `expert-ingestion` to inline/port `clean_opt_str*`, `normalize_fips_series`/`load_ct_planning_region_map`, `compute_confirmation_notice_reason_shares`, the 7 `state_topic_metrics` helpers, and `derive_eric_cycle_membership` (with parity tests against `b670ddbd07`), then drop `eavs` from `pyproject.toml`.
- **P2 — Audit carried-over survey tables (`eavs-migration`):** Confirm which catalog survey tables are still built outside `dad_data` and whether native `dad_data` contracts can reproduce them.
- **P2 — Resolve `moved_rows.csv` & `wait_times_ingest.py` (`eavs-migration`):** Vendor/verify `moved_rows.csv` for `survey_error_evidence` and decide whether to migrate `wait_times_ingest.py` from `652605c` into `tools/wait_time_poller/` or retire its README reference.
- **P3 — Decouple non-live `urn:eavs-clc:*` identifiers (`eavs-migration`):** Coordinate with `expert-silver-tools` after checking downstream ODCS consumers (leaving live R2 bucket/pointer keys untouched).
- **Ongoing — Track open upstream PRs (`eavs-upstream`):** Rebase/verify `#39, #40, #41, #42, #44, #45` (commit `71a677a`) as `civictechdc/eavs_clc` merges upstream commits; consider re-proposing `767e2d6`'s USDA link / `combined.parquet` fixes (recoverable from `767e2d6` / `652605c`) as a separate upstream PR.
