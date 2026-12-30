# Quality & Publish Pod Brief (`docs/context/quality-publish.md`)

- **Owned paths:** `publish.py`, `publish_gates.py`, `publish_catalog.py`, `publish_changes.py`, `publisher_discovery.py`, `catalog_links.py`, `catalog.json`, `publishers.json`, `eavs-clc.discovery.json`, `eavs-clc.policy_grant.json`, `sources/survey_*` (`114` files), `answers/assets/**`, `tests/test_publish.py`, `tests/test_publish_cas.py`, `tests/test_publisher_discovery.py`, `tests/test_publish_gates.py`, `tests/test_catalog_links.py`, `tests/test_midterm_votes.py`, `tests/test_wave_s2s3_stitch.py`, `tests/test_survey_rules.py`, `tests/test_survey_136_138.py`, `tests/test_odd_survey_numbers.py`, `tests/test_corrections.py`, `tests/test_ways_of_voting.py`, `tests/test_survey_shifted_parts.py`, `tests/test_survey_put_right.py`, `tests/test_survey_office_comments.py`, `tests/test_wrong_rows.py`, `tests/test_survey_oom_parity.py`, `tests/test_survey_oom_twins.py`, `tests/test_survey_odd_offices_oom.py`, `tests/broken_rows.json`
- **Last verified commit:** `bb17a02a` (2026-12-29)
- **Expert pod:** `expert-quality-publish`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [ingestion.md](ingestion.md) · [site.md](site.md) · [devops-infra.md](devops-infra.md)

## Mental Model

This pod checks 38 survey tables with `survey.yml` and publishes the R2 catalog with `publish.py` (`611L`), `publish_gates.py` (`155L`), `publish_catalog.py` (`498L`), `publish_changes.py` (`209L`), and `catalog_links.py` (`328L`).
`publish.py` merges `out/answers/` into the live catalog (carrying over tables built elsewhere, e.g., survey tables), writes content-addressed immutable objects so older releases never break, verifies Parquet schema parity + HTTP readback, and swaps `ddk-catalogs/eavs-clc/current.json` atomically.
By default, `uv run python publish.py` rehearses the full release locally into `out/rehearsal` without touching live storage; `--publish` and `--restore ID` require R2 credentials.
Five stop conditions block both rehearsal and `--publish`: missing/stale `finished.json`, non-empty `wrong_rows`, unchecked replacement survey inputs (`survey_inputs_digest`), unaccepted value diffs vs. live (`expected_changes.json`), and a table that no link reaches (`unlinked_tables`).
DocSpec and the site build both read the corrections and evidence in `answers/assets/**`, and `catalog.json` (`478L`) now coordinates `4` federated peer catalogs (`spicyentities`, `refspec`, `spicygov`, `congressional-tech`).

## Architecture & Key Anchors

- `publish.py:whole_answer` (`611L`) — custom `httpx` transport replacing DDK's default HTTP reader (which silently truncates responses at 8 MiB); wired into `publish.py:ONLINE` (`120s` timeout against `https://dad.spicygov.ai`).
- `publish.py:survey_inputs_digest` & `publish.py:unchecked_survey` — delegate to `publish_gates.py:survey_inputs_digest` / `publish_gates.py:check_survey_freshness` (`155L`, re-exported by `read.py`) verifying all `SURVEY_TABLES` together so split-brain releases fail closed.
- `publish_changes.py:unexpected_changes` & `publish_changes.py:old_sources` (`209L`) — live-vs-candidate diff comparison and prior-source resolution extracted from `publish.py`.
- `publish_catalog.py:add_texts` (`498L`) & `publisher_discovery.py` (`220L`, `06adff01`) — combine publisher copy with the D36 review in `eavs-clc.discovery.json` (`discovery_sha256` pinned in `catalog.json`), validate `eavs-clc.policy_grant.json`, and allow strict lowercase-hex `sourceSha256` rebinds on pre-D36 catalogs while preserving exact `kind`/`datasetId`/`contractId`/`object`/`version` identity.
- `catalog.json` (`478L`, `bee2af4`, `73902c7`, `50317f1`, `7647ffe`) — declares `21` `added` tables, `1` `retired` table, `12` `concepts` (incl. `6` RefSpec closeMatch authority concepts + unified `urn:ddk:eavs:concept:race-taxonomy-vintage` replacing `race-schema-vintage`), `25` `linked` intra-catalog relationships (incl. `14` spine links + `dim_postal_district` + `stage_reconciliation_county`), and **`4` multi-peer `peers` entries** (`spicyentities`, `refspec`, `spicygov`, `congressional-tech`).
- `catalog_links.py:add_links`, `catalog_links.py:add_peer_links`, & `catalog_links.py:merge_concepts` (`328L`, `50317f1`) — enforces single vs. composite keys, ordered many-to-one target keys, `when` guards, and **`source_when` peer link guards**: links `irs_990_*` -> `spicyentities:entity-identifiers` (`funder_ein` with org/EIN non-merge guard) & `spicygov:irs-eo-bmf`, `purcell_litigation_cases` -> `spicygov:scdb-cases` (`source_when: {source_feed: "scdb_2026_01"}`, isolating CC BY-NC 3.0 US SCDB rows in the peer catalog), and `dim_state` -> `spicygov:cisa-dotgov-domains` & active `spicygov:openstates-people` (`dd-d4js` & `seh0dd-nynu` closed).
- `publishers.json` (`179L`) — publisher URLs/licenses (`own` = CC BY 4.0 for compiled tables; LegiScan CC-BY-4.0 & upstream terms retained).
- Survey rules, baselines & assets: `sources/midterm_votes.csv` (`e25fefd`, `sege0dd-2vca` closed: AL 2014 certified governor `1,180,413` + TX/WY 3 backfilled county-years), `sources/survey_*` (`114` files: `61` `.json`, `46` `.sql`, `7` `.csv`), `answers/assets/corrections.csv` (`43,619L`), `upstream_errata.csv` (`3,934L`), `maine_places.csv` (`930L`), `doubtful_numbers.csv` (`523L`, disjoint from `corrections.csv`), `ct_town_planning_region_fips.csv` (`170L`), `historical_geo_overrides.csv` (`146L`), `table_corrections.csv` (`93L`), `check_tests.csv` (`10L`), `state_files.csv` (`2L`).
- CI: `.github/workflows/check.yml`, `.github/workflows/survey.yml` (Monday 12:17 UTC + PR/push across 38 `survey_*` targets), `.github/actions/docspec/action.yml`.

## Invariants & Gotchas

- **Never bypass `whole_answer` or alter live pointer paths:** DDK's default HTTP reader truncates at 8 MiB; `dad.spicygov.ai` and `vote.civictechdc.org` depend on `catalog.json`'s exact `pointer_key` and `release_prefix` ([TRADEOFFS.md](TRADEOFFS.md) §4).
- **Optimistic concurrency, rehearsal prefix & explicit authorization:** Pointer swaps fail closed on ETag mismatch — re-read live state before retrying, rehearse first with `R2_BUCKET_NAME=dad-spicygov` (default `"rehearsal"` hashes `s3://rehearsal` into `release_id`, producing a different lockfile than `--publish`), verify `0` `rehearsal` leaks in `out/release/`, and never run `--publish` or `--restore` without explicit authorization. Live release `1ec2addd...` (`06adff01`, replacing `0580d931...`, `111` datasets, `40` new Parquets) shipped all `28` Wave 2/3 mirrors and `#185` plain-English copy; watch `urn:ddk:publisher:discovery` headroom (`481,856 / 524,288` B = `91.9%` of the 512 KiB D1 viewer cap).
- **Cross-pod blast radius of `answers/assets/**`:** Edits to `corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, or `state_files.csv` also trigger `.github/workflows/site.yml` (copied into `site/dist/data/`).
- **The survey from the government's file & release rule:** `survey_filed` (25.6M rows) and `survey_offices` read the EAC workbook; `survey_moved_rows.csv`, `survey_added_up_again.csv`, and `survey_zeros_2006.csv` feed `survey_moved_answers -> survey_put_right -> survey_final_answers` (and `survey_filed_words -> survey_words`), building `timeseries.sql` and all survey checks in one run. Release survey tables only from a fresh passing `ddk run` matching `survey_inputs_digest`.
- **Multi-peer federation & noncommercial license isolation (`50317f1`):** A release pins every peer catalog's checksum in `catalog.json:peers` (rebuilding `funder_ein` and `spicygov` links while keeping other links, requiring each peer catalog to stay listed under `peers`); keep `entity_kind`/`source_system` conditions on EIN links (`CATALOG-KEY-INCOMPLETE`) and `source_when` on `purcell_litigation_cases -> spicygov:scdb-cases` so CC BY-NC 3.0 US rows are never copied into `dad_data`. Update `deploy/spicygov/federation.json` in `data-design-kit` *after* publishing here and *before* the next peer release.
- **`expected_changes.json` acceptance scoping:** `publish_gates.VALUE_RULES`, `SCHEMA_COLUMN_RULES`, and `ROW_GROUP_RULES` fail closed on unknown rules, malformed items, or unscoped value acceptances (AST-tested against `ddk.table_compare`).
- **Two `table_corrections.csv` files & curated-asset disjointness:** `answers/assets/table_corrections.csv` (`93L`, checked by `answers.py:unused_corrections`) ≠ `site/src/data/table_corrections.csv` (`1,140L`) ≠ `answers/assets/corrections.csv` (`43,619L`). Keep `doubtful_numbers.csv` strictly disjoint from `corrections.csv` (`tests/test_corrections.py:find_doubtful_correction_overlaps`) and keep 10-digit remapped corrections on canonical `canonical_geo_id` in `upstream_errata.csv`.
- **Official counts, #136/#137/#138 & DataFusion 4 GB `FairSpillPool` SQL invariants:** Keep `ways_fit_official_count` (`<= 5%`), `exact_canvass` `#136` guards, `#137/#138` zero-list/NJ guards, and DataFusion single-reference (`1x`) CTE / `RIGHT JOIN` / window-rank median rules across `sources/survey_*.sql` (keeping peaks `<= 1.9 GiB`).

## DI Seams & Test Surface

- Storage adapters (`LocalFilesystemStorageAdapter`, `CloudflareR2StorageAdapter`, `R2S3StorageAdapter`), `http_transport=whole_answer`, and optional `expected_path` / `root` / `inputs_digest` kwargs on `publish_changes.unexpected_changes` / `publish.unchecked_survey` allow offline DI testing without live R2 credentials.
- `tests/test_catalog_links.py` (`991L`) builds and reads DDK catalogs offline with local Parquet files and verifies `when`, `source_when`, and target-key ordering guards.
- Fast tests:
  - `uv run pytest tests/test_publish.py tests/test_publish_gates.py tests/test_publish_cas.py tests/test_publisher_discovery.py tests/test_catalog_links.py tests/test_midterm_votes.py tests/test_wave_s2s3_stitch.py`
  - `uv run pytest tests/test_survey_rules.py tests/test_survey_136_138.py tests/test_odd_survey_numbers.py tests/test_corrections.py tests/test_wrong_rows.py tests/test_survey_oom_parity.py tests/test_survey_oom_twins.py tests/test_survey_odd_offices_oom.py`
  - `uv run ruff check . && uv run ruff format --check .`
- Regression fixture: `tests/broken_rows.json` anchors `tests/test_wrong_rows.py`.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Publish safety default | Rehearsal-by-default CLI (`--publish` required for R2 writes) | Publish-by-default — invites accidental live catalog swaps | `publish.py` · [TRADEOFFS.md](TRADEOFFS.md) §6 |
| Race-standard concept | One URN, `urn:ddk:eavs:concept:race-taxonomy-vintage`, set in `catalog.json:concepts` | `race-schema-vintage` as kept name — 3 live columns vs 8, and tools already write the other | `catalog_links.py:merge_concepts` |
| Peer links & SCDB NC isolation | Declared in `catalog.json:peers` with `when`/`source_when` guards (`50317f1`) | Copying CC BY-NC 3.0 US SCDB rows into `dad_data` — conflicts with CC BY 4.0 compiled tables | `catalog_links.py:add_peer_links` |
| Retired table handling | Content-addressed objects + `retired` list in `catalog.json` | Deleting old Parquet objects — breaks pinned historical releases | `catalog.json` |
| `docspec-rs` CI build | Pinned commit at `opt-level=1` (~20m cached) | Full `opt-level=3` release compile — slower CI with minimal win on small tables | `.github/actions/docspec/action.yml` |

## Refactor Backlog

- **Publish decomposition:** `publish.py` (`611L`, after carving `publish_gates.py`, `publish_catalog.py`, `publish_changes.py`, `catalog_links.py`) stays clean; keep catalog assembly separate from R2 verification/CAS swap helpers.
- **Large & near-cap test ratchets:** `tests/test_survey_rules.py` (`1,640L`) and `tests/test_odd_survey_numbers.py` (`1,659L`) may not grow; watch `tests/test_publish.py` (`992L`) and `tests/test_catalog_links.py` (`991L`) — add new publish/link suites in focused sibling files (like `tests/test_wave_s2s3_stitch.py` `268L`).
- **Asset hygiene, D36 budget & rollback GC (`serc3dd-xbi7`):** Default `publish.py` `owned_prefix` from `catalog.json`, add a `>= 85%` D36 discovery size alarm before hitting the 512 KiB cap (`91.9%` used), tighten `> 48`-char Gold contract titles (`cd_zcta_manski_bounds`, `nv_washoe_mail_cure_transit`), sync `data-design-kit/deploy/spicygov/federation.json` for `1ec2addd...`, audit `answers/assets/table_corrections.csv` (`93L`), and add reachability-gated GC for `dad-spicygov` `data/*` blobs across retained rollback pointers.
