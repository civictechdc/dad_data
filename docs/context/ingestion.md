# Ingestion Pod Brief (`docs/context/ingestion.md`)

- **Owned paths:** `read.py`, `read_http.py`, `sources/*` (excl. `survey_*`), `shared/`, `functions/`, `project.ddk.json`, `sources.odps.json`, `limits.json`, `pyproject.toml`, `uv.lock`, `tests/test_read.py`, `tests/test_read_privacy.py`, `tests/test_contracts.py`, `tests/test_ers_contracts.py`, `tests/test_eric_membership.py`, `tests/test_precinct_towns.py`, `tests/test_notice_reason_shares.py`, `tests/test_state_survey_ratios.py`, `tests/test_midterm_votes.py`, `tests/test_tier1_federal_companions.py`, `tests/test_spicygov_civic_context.py`, `tests/test_legiscan_gold.py`, `tests/test_federated_rollups.py`, `tests/test_wave_s2s3_stitch.py`
- **Last verified commit:** `e2def899` + ERS pillar & `read_http.py` seam (2027-01-01)
- **Expert pod:** `expert-ingestion`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [eavs-upstream.md](eavs-upstream.md)

## Mental Model

`ddk run` orchestrates source ingestion from `project.ddk.json` (`308L`, `282` artifacts) and invokes `read.py` to download raw files and emit plain-text Arrow tables.
`read.py` (`1,378L`, with HTTP/TLS/robots seam carved into `read_http.py`, `208L`) **changes zero data values**: all cleaning, casting, and normalization live in SQL inside each source contract (`sources/*.json`, `267` total: `206` non-survey / `61` survey; `227` non-survey files + `114` `survey_*` files = `341` total).
Four big formats stream incrementally out of ZIP/gzip archives via `read.py:STREAMED`; all other formats dispatch through `read.py:READERS`.
Privacy and XML-bomb guards fail closed before values leave `read.py`: `read.py:PRIVATE` stops on voter-identifying columns and `read.py:XML_FORBIDDEN` rejects DTD/entity declarations.
Custom table functions live in `functions/` (`60` function subdirs + shared `functions/_eavs_core/` helper package); **`0` `eavs` imports remain anywhere in `dad_data`** and `pyproject.toml` dropped the `eavs` pin (`data-design-kit` pinned at `a941c7dd`; MIT-derived attributions stay in `LICENSES/eavs_clc-MIT.txt`).
Shared SQL/metadata fragments live in `shared/` (`29` files), `limits.json` caps ingestion at `compute_threads: 4` and 8 GiB memory/scratch, and `28` newly pinned Wave 2/3 mirror contracts (`6.88 MiB`) sit staged locally awaiting Wave 4C authorized R2 upload.

## Architecture & Key Anchors

- `read_http.py` (208L, re-exported by `read.py`) — OS-trust `truststore` TLS verification (`_tls_context`, failing closed on `verify=False` / disabled hostname or cert checks), per-host `Protego` `robots.txt` gating (`site_rules`, `refuse_closed`, `_SITE_HOST_LOCKS`), polite HTTP/R2 client factories (`_http_client`, `_r2_http_client`), and response safety (`checked_response`, `refuse_html_stub`, `HTML_STUB`).
- `read.py:READERS` — format dispatch table (15 formats: `csv`, `cast_choices`, `cast_votes`, `excel`, `fixed`, `html`, `json`/`socrata`/`usaspending`/`arcgis`/`jsonapi`, `parquet`, `pdf`, `ranked_votes`, `xml`).
- `read.py:STREAMED` — formats unpacked incrementally (`csv`, `cast_choices`, `cast_votes`, `fixed`) to bound peak RAM.
- `read.py:PRIVATE` & `read.py:refuse_private_file` — case-insensitive voter-PII guard (allows aggregate year columns such as `births2020`); `refuse_private_file` centrally normalizes headers/keys via `column_name()` across every reader, including `cast_votes` (contest titles too), `cast_choices` (the whole header), JSON:API answers, and `ranked_votes` (recursively screening `CvrExport_*.json`, including top-level keys, `Original`/`Modified` even when inactive, `Marks`, and nested dicts). `read.py:_observed_keys` follows JSON to any depth and raises if it can't. `read.py:read_xml` screens attribute names in the whole file but element names only inside the rows it reads: IRS 990 files name an `SSN` element elsewhere, so screening every element would stop those sources.
- `read.py:_is_ignored_zip_member` & `read.py:_matching_zip_members` — wildcard ZIP archive filter normalizing `\` to `/` and skipping directory entries, `__MACOSX/` trees (case-insensitive), `._*` AppleDouble files, and `.DS_Store` across `files_inside()` and `read_ranked_votes()`, failing closed with `ValueError` when no real data member matches.
- `read.py:XML_FORBIDDEN` — rejects `<!DOCTYPE` and `<!ENTITY` before XML parsing.
- `read.py:MIRROR_KEY_RE` — strict SHA-256 content-addressed mirror key regex (`raw/dad_data_mirrors/<64-hex>/<filename>`); `65` mirror pins across `sources/*.json` (including `28` Wave 2/3 staged mirrors totaling `6.88 MiB`).
- `read.py:rows_inside` & `read.py:beside` — archive extraction and side-by-side column join asserting duplicate columns match identically.
- `read.py:survey_inputs_digest` — re-exported from `publish_gates.py` (which owns `SURVEY_FILE_TABLE` and hashes `functions/says_no_answer` + `functions/county_key` too) for `publish.py` (`expert-quality-publish`) and `read.py`.
- `functions/_eavs_core/` — shared pure-Python/Arrow helpers (`0` `eavs`/`loguru` imports, MIT-derived per `LICENSES/eavs_clc-MIT.txt`): `io_helpers.py` (`129L`), `fips_helpers.py` (`158L`), `sentinels.py` (`255L`), `coverage.py` (`570L`, `MIN_COVERAGE_SHARE = 0.80`), `topic_helpers.py` (`407L`, shared `RateSpec`, active-sibling joint subsets, year/key guards, `LIST_MAINTENANCE_METHODOLOGY_NOTE`).
- Native table functions (`0` `eavs` imports): `functions/state_survey_ratios/rules.py:run_state_survey_ratios`, `functions/notice_reason_shares/rules.py:compute_confirmation_notice_reason_shares`, `functions/precinct_towns/rules.py:load_ct_town_table`, and `functions/eric_membership/rules.py:derive_eric_cycle_membership` (`eric_membership_timeline.csv` `38L`).
- **Wave 1C–3C + ERS source contracts:**
  - `sources/ers_ruca_2020_zip.json`, `sources/ers_far_2020_zip.json`, `sources/ers_county_typology_2025.json` (`tests/test_ers_contracts.py`) — USDA ERS rural-urban, food-access/frontier, and county typology companion contexts.
  - `sources/midterm_votes.csv` & `sources/midterm_votes.json` (`e25fefd`, `sege0dd-2vca` closed) — AL 2014 certified gubernatorial canvass (`1,180,413` across `67` counties) + TX 2010 `48207`, TX 2022 `48165`, WY 2006 `56029` backfills (`tests/test_midterm_votes.py` `240L`).
  - `7` Ring-1 `k>=11` panel rollups (`sources/me_absentee_panel_*_k11_rollup.json`, `sources/nv_washoe_mail_*_k11_rollup.json`, `sources/ut_nvra_panel_k11_rollup.json`) + `7` curated Silver non-PDF mirrors (`sources/silver_{ces_state_year,fl_evid_hourly_checkins,ga_rla_audit_summary,geojson_precinct_coverage,openelections_county_summary,state_precinct_turnout_excel,tx_2024_vtd_county_summary}.json`; `d517893`, `55d45bd`).
  - `sources/census_cd_zcta_manski.json` + `4` LegiScan GAITS Pro 2007–2027 contracts (`sources/legiscan_{election_bills_summary,election_rollcalls,legislator_crosswalk,bill_texts_2025_2026_index}.json`; `2484ae1`, `c95637d`, `fa6f64c`).
  - `5` federated SpicyRegs/SpicyGov mirrors (`sources/federated_{fec_election_summary,irs_election_finance,fjc_judges,cisa_dotgov_coverage,openstates_summary}.json`; `b525221`, `6b28ca7`, `27abe59`, `e01f81e`).
  - Tier-1 federal companions (`a57ff79`, `e01f81e`, `dd-qf60` Tier 1): `sources/eac_notices_of_clarification.json`, `sources/eac_engineering_change_orders.json`, `sources/eac_eavs_2026_crosswalk.json`, and `sources/federal_election_authority_anchors.{json,csv}`.
  - Legacy Silver mirror compatibility (`da3a9df`, `dwg-s565` closed): `sources/silver_enr_ballot_mode_rollup.json` & `sources/silver_coverage_rollup.json` preserve `transformLogic` reading `is_certified_complete`/`enr_is_certified_complete` from currently pinned R2 mirrors while emitting `all_precincts_reported`/`enr_all_precincts_reported`.
- Config files: `project.ddk.json` (`308L`, `282` artifacts), `sources.odps.json` (`279L`), `limits.json` (`compute_threads: 4`, `batch_rows: 8192`).

## Invariants & Gotchas

- `sources/eric_exit_registration.json` keeps active, inactive and total registration as filed. `registration_parts_disagree` is empty when any count is absent. In November 2026 all 64 Colorado counties have a larger total than the sum of both parts. Exclude those totals from rates.
- Connecticut presidential returns use former counties. Alaska reports one statewide total in the 2020 and 2024 files. Keep the original reporting area in `presidential_votes`. The shared county rules reject the retired Valdez-Cordova code `02261` in either modern vintage.
- `read.py:raw_table` fills missing `optional_columns` with nulls after checking the actual file. Older election result mirrors lack the contest count and top-race votes across voting methods. Never estimate either from the method totals.
- The Utah panel reader maps the old `ALL_SUPPRESSED` date to null. `snapshot_key` keeps the pooled row identifiable and `is_all_suppressed` marks it.
- `functions/office_fips/function.json` selects a ten-digit geography code for joins. Corrections in `answers/assets/historical_geo_overrides.csv` take precedence over the filed code.
- `functions/election_day/function.json` calculates the November day before calling `make_date`. This avoids a date-to-integer cast that DuckDB rejects. The judicial timing tests run the same expression as DocSpec.
- `sources/pa_mail_ballots_by_status.json` requires server-side grouping. It groups county names regardless of letter case and surrounding spaces before choosing companions by year. It hides counts below 11 and the smallest eligible companion, including ties. Retain the status keys and null counts through the answer build. `tests/test_mail_answers.py` exercises the source through DocSpec.
- `answers/sources.json` records external builders `companions/state_admin/direct_sw_ga_local.py` and `companions/state_admin/direct_em_me.py`. Their summaries still derive from individual ballots. Enforce suppression on read even for older extracts.
- **Zero value mutation in `read.py`:** Never add statistical cleaning, sentinel mapping, or type coercion inside `read.py`; encode cleaning in contract SQL.
- **Ballot privacy:** A [method](../../sources/silver_cvr_ballot_method_rollup.json) total of zero is a reported value. A hidden total stays null, as do its agreement grades in the [ballot records](../../sources/silver_cvr_county_forensics_rollup.json) and [coverage](../../sources/silver_coverage_rollup.json) mirrors. The reader converts an empty `suppression_reason` to null.
- **Fail-closed PII stop:** `refuse_private_file` normalizes incoming names with `column_name()` and refuses the entire file even when a contract selects only non-PII columns (or when keys appear in inactive `ranked_votes` `Original`/`Modified` dicts). Do not weaken `read.py:PRIVATE`.
- **Wildcard ZIP hygiene:** `files_inside()` and `read_ranked_votes()` share `_matching_zip_members` / `_is_ignored_zip_member`, normalizing `\` -> `/` and skipping directories, `__MACOSX/`, `._*`, and `.DS_Store`, and raising `ValueError` when no real data member matches.
- **Pre-commit `sha256` verification & missing-`raw` recovery:** `fetch()` rejects invalid/null/empty `sha256` pins before I/O, validates pinned `sha256` before committing `raw` (for non-`by_hand` downloads, via sibling temp staging + `os.replace`) or writing `record_file` (including `by_hand` files), and re-fetches/prompts whenever `raw` is missing even if `record_file` exists.
- **Polite HTTP, OS-trust TLS & robots:** `read_http.py` sends `USER_AGENT = "civictechdc/dad_data (+https://dad.spicygov.ai)"`, validates HTTPS via `truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)` (`_tls_context`, never `verify=False`), serializes per-host `Protego` robots checks (`_SITE_HOST_LOCKS`), caps `Retry-After` at 120s (in `read.py`), and rejects HTML error stubs (`HTML_STUB`).
- **Exact mirror key format & Wave 4C staging:** Changing `MIRROR_KEY_RE` breaks archived R2 mirrors in `DEFAULT_RAW_R2_BUCKET` (`dad-spicygov-raw`). The `28` Wave 2/3 mirror contracts (`6.88 MiB`) are staged locally and not yet uploaded to R2 until Wave 4C authorization; CI validates them via `--allow-missing` and offline contract/DocSpec tests (`a5bdc2d`).
- **DocSpec empty-column & year-coercion guards:** Survey columns absent from a source arrive as all-null columns; `notice_reason_shares` and `state_survey_ratios` share `functions/_eavs_core/topic_helpers.py:{drop_empty_data_columns,extract_valid_years,normalize_year_column}` to keep key columns intact, reject non-integer/boolean `Year` values, coerce valid `Year` to `Int64`, and return typed empty frames on empty/all-null inputs.
- **Native-DDK migration complete (`seeufdd-159w`, `seeufdd-k5bb` closed):** `0` `eavs` imports remain anywhere in `dad_data` and `pyproject.toml` no longer pins `mikewolfd/eavs_clc`; keep MIT provenance notices in `LICENSES/eavs_clc-MIT.txt`.

## DI Seams & Test Surface

- Pure-Python dispatch: `READERS` maps format names to standalone readers accepting `(bytes | Path, read)`; `read_http.py` exposes DI seams (`_tls_context(verify=..., factory=...)`, `site_rules(..., getter=..., verify=...)`, `_http_client(verify=...)`, `_r2_http_client(token, verify=...)`); `derive_eric_cycle_membership(..., timeline_path=...)`, `load_ct_town_table(ct_crosswalk_path=...)`, `run_notice_reason_shares`, and `run_state_survey_ratios` inject inputs directly with zero monkey-patching.
- Fast tests:
  - `uv run pytest tests/test_read.py tests/test_read_privacy.py tests/test_contracts.py tests/test_ers_contracts.py tests/test_midterm_votes.py tests/test_tier1_federal_companions.py tests/test_spicygov_civic_context.py tests/test_legiscan_gold.py tests/test_federated_rollups.py tests/test_wave_s2s3_stitch.py`
  - `uv run pytest tests/test_eric_membership.py tests/test_precinct_towns.py tests/test_notice_reason_shares.py tests/test_state_survey_ratios.py`
  - `uv run ddk check project.ddk.json && uv run ddk check answers.ddk.json`
  - `uv run docspec --limits limits.json test-functions --catalog functions` (requires the `docspec` binary).
- Cross-pod check: changes to `read.py:survey_inputs_digest` require `tests/test_publish.py`; changes to `functions/state_survey_ratios/run.py` re-exports require `tests/test_answer_tables.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Format dispatch | One-function-per-format in `READERS` | Monolithic reader switch — couples unrelated formats and hurts isolation | `read.py:READERS` |
| Polite HTTP retries | Per-host locks + `Protego` robots + jittered retries | Unthrottled parallel fetches — triggers portal `429`/`5xx` blocks | `read_http.py:_SITE_HOST_LOCKS` |
| Native DDK migration | Dropped `eavs` pin from `pyproject.toml` after porting all functions & assets natively | Carrying a permanent fork pin — causes drift against upstream `civictechdc/eavs_clc` | [TRADEOFFS.md](TRADEOFFS.md) §1 · [eavs-upstream.md](eavs-upstream.md) |
| Legacy Silver mirror reads | Keep `transformLogic` aliases on pinned R2 mirrors (`da3a9df`) until Wave 4C mirror re-upload | Immediate rename without read-fallback — broke `ddk run` against live pinned mirrors | `sources/silver_enr_ballot_mode_rollup.json` |

## Refactor Backlog

- **God-file seam extraction (`tk` `seicdd-w1e8`):** `read.py` (`1,378L`, down after carving `read_http.py`, `208L`) still mixes R2 mirror fetching, archive streaming, format readers, and privacy guards — continue no-growth ratchet and split along those seams by coordinating `answers_receipts.py:recipe()` and `.github/workflows/survey.yml`.
- **Wave 4C staged mirror uploads (`serc3dd-7x9s`, `dd-3pnb`, `dd-bn95`, `dd-vcjs`, `dd-gi9y`):** Upload the `28` locally staged Wave 2/3 mirrors (`6.88 MiB`) to `r2://dad-spicygov-raw/raw/dad_data_mirrors/` under explicit authorization, then verify full `ddk run` parity.
- **Tier-2 federal companions (`dd-qf60`):** Acquire DOJ CRT Voting Section cases/consent decrees, EAC HAVA grants/expenditures, PRC `N2024-1`/ACD, USPS `IMb` reports, full 2017/2022 ALFIN Census of Governments, and longitudinal `cisa-dotgov` delta.
- **ERIC timeline unification (with `expert-site`) & deferred `dd-wy4b`:** Reconcile `functions/eric_membership/eric_membership_timeline.csv` (`MN` `2014-08-01`) vs `site/src/data/eric_membership_timeline.csv` (`MN` `2014-09-01`), and keep `dd-wy4b` (House 101st–107th term dates) deferred pending Mike's PR-scope choice (`15`-edit vs `52`-edit) + pre-PR `STATUS.md:11` sanitization.
- **Large contract config & test ratchet:** Review `functions/state_survey_ratios/function.json` (`1,107L`) and keep `tests/test_read.py` (`1,838L`) under strict no-growth ratchet.
