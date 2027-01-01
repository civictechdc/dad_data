# Data Engineering, Quality, Integrity & Insights Guidelines (`dad_data`)

Standards governing how `dad_data`, `site/`, and upstream `eavs_clc` ingest, validate, safeguard, join, explain, and serve civic election data. Use this guide alongside [`CODE_STYLE.md`](CODE_STYLE.md), [`TEST_PLANNING.md`](TEST_PLANNING.md), [`DOC_STANDARD.md`](DOC_STANDARD.md), and [`DESIGN_GUIDELINES.md`](DESIGN_GUIDELINES.md) whenever adding a source, transform, join, check, contract, or public view.

> **Core Thesis:** Build an immutable, sentinel-honest, bitemporally versioned data spine before building views—and never ship a number, chart, or search hit that hides missingness, collapses provenance, or cannot survive hostile peer review in two plain sentences.

---

## 1. Data Engineering (`L0 → L3` Spine & Bounded-Resource Pipelines)

Separate pipeline stages into four strict, versioned layers so downstream pages and research extracts reuse one trusted foundation instead of reinventing joins:

| Layer | Responsibility & `dad_data` Home | Non-Negotiable Contract |
| --- | --- | --- |
| **`L0` Immutable Raw** | Original agency downloads, errata PDFs, and R2 prefix `raw/dad_data_mirrors/` (`read.py`) | Byte-faithful, never edited in place; every errata release gets a new pinned version and SHA-256 receipt |
| **`L1` Canonical Silver** | Sentinel-preserved, schema-validated tables (`sources/*.json`, `tools/r2_silver_intake/`) | Closed-world ODCS/DDK gate before write; zero silently dropped rows or negative analytical counts |
| **`L2` Join Spines** | Versioned geography, policy, and demographic bridges (`answers/assets/maine_places.csv`, `sources/city_counties.json`, Policy Survey, CVAP) | Every key carries explicit grain, vintage, and crosswalk provenance; zero silent string-sliced FIPS hacks |
| **`L3` Consumer Views** | Deterministic single-thread answer tables (`answers/`, `answers.py`) and dual-mode site views (`site/`) | Reproducible from `L1 + L2` (`answers/limits.json` `compute_threads: 1`); zero hand-edited outputs |

### Default to less work & bound every artifact lifetime

- **Single-pass hashing & streaming shards:** Fuse `(sha256, md5, etag)` verification into one pass rather than rereading export trees. Stream-roll bounded Parquet shards (`tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:DEFAULT_SHARD_MAX_BYTES`, `180 MiB`, under `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:MAX_SINGLE_PUT_BYTES`, `280 MiB`), and release wide intermediates after their last consumer instead of pinning them for end-of-job checks.
- **Vectorized columnar work & explicit engine bounds:** Prefer PyArrow columnar casts and DuckDB `SEMI JOIN` / `GROUP BY` pushdown over row-wise `.to_pylist()` loops. Bind every DuckDB session with explicit `memory_limit`, `max_temp_directory_size`, and `temp_directory` spill paths (`tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:DEFAULT_MEMORY_LIMIT`, `tools/r2_silver_intake/r2_silver_intake/intake/silver_odcs_gate.py:DEFAULT_MAX_TEMP_DIRECTORY_SIZE`)—an engine setting alone does not cap total process RSS.
- **Magic-byte sniffing & safe streaming decode:** Inspect magic bytes (`PK\x03\x04`, `\xd0\xcf\x11\xe0`, `<s:Workbook>`) *before* filename suffixes so CSV exports named `.xlsx` never strand in Excel readers. Decode legacy civic CSVs incrementally (`UTF-8` → `cp1252`, or `iso-8859-1` when undefined CP1252 bytes `0x81,0x8D,0x8F,0x90,0x9D` appear per `tools/r2_silver_intake/r2_silver_intake/intake/adapters/archive_unpacker.py:_has_undefined_cp1252_byte`); never use blanket `strict_mode=false` fallbacks. Guard XML/GIS inputs with `read.py:XML_FORBIDDEN` (`<!DOCTYPE`/`<!ENTITY` rejection) and byte caps before native parsers run.
- **Polite acquisition & graceful `403` degradation:** Enforce `robots.txt` per host via request hooks with an explicit `User-Agent` (covering redirects and pagination, never caching `403`/`429` as allow-all) and honor `"by_hand": true`. On upstream `403` refusals, preserve prior verified partition rows with explicit warning annotations and retained refusal evidence so healthy siblings still update.

### Explicit reuse, custody & recovery

- **Content-addressed keys, never names or mtimes:** Gate builds on input digests and processing definitions (`answers.py:recipe`, `(manifest_sha256, schema_version)`), never filenames, timestamps, or row counts. For grouped multi-input outputs, freshness checks (`--only-stale`) compare all pre-admitted input digests against the union of emitted *plus* runtime-skipped digests.
- **Atomic completion & untruncated lineage:** Write per-input completion manifests only after *every* per-input artifact and shared accumulator flushes; never treat one leftover file as proof of completion on `--resume`. Keep uncapped error lists separate from `skipped_sample` caps, emit untruncated companion lineage sidecars whenever catalogs shorten `raw_r2_keys`, and read mutable pointer ETags directly from origin storage with `if_match=prior_etag` and no-store cache headers.
- **Live-merge conservation & disjoint runners:** On `--merge-live` releases (`tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:_merge_live_catalog_entries`, `tools/r2_silver_intake/r2_silver_intake/cli/publish_silver_release.py:_merge_live_cluster_indexes`), verify per-key closure *and* zero globally lost raw sources—and ensure `--dry-run --merge-live` fetches live catalog state, indexes, and release ordinals instead of returning stub values. Enforce 1:1 disjoint ownership across parallel intake runners so no archive cohort double-emits.
- **Reuse authoritative upstream parsers & spines (1 source of truth per layer):** Keep `$HOME/Work/spicy-stack/spicy-docs` as raw acquisition/stateless lexical parsing (`spicy_docs_citations` `strict`/`balanced` with `truncated=False` restricted to prose columns and federal-kind allowlists—excluding non-prose errata tables; closed-roster `spicy_docs_persons` strictly for public-official rosters, never voter-file PII), `$HOME/Work/spicy-stack/RefSpec` as Ring-1 canonical registries, and `$HOME/Work/spicyentities-v2` as Ring-2/3 durable entity graphs (no uncorroborated `(name, state)` merges). Never hand-roll rival regexes or duplicate statutory tables.
- **Upstream `eavs_clc` parity:** Keep `$HOME/Work/eavs_clc` minimal and upstream-PR-clean for `civictechdc/eavs_clc`; migrate custom fork transforms natively into DDK `dad_data` (see [`CODE_STYLE.md#8-eavs_clc-upstream-parity--native-ddk-migration-policy`](CODE_STYLE.md#8-eavs_clc-upstream-parity--native-ddk-migration-policy)).

---

## 2. Data Quality (EAVS, Census, ODCS & DocSpec Rigor)

Treat every government dataset as an institutional artifact filled out under real statutory constraints—never as a clean lab table.

### Honest missingness & sentinel preservation

- **Never coerce missingness to `0`.** Keep EAVS sentinels (`-88` inapplicable, `-99` unreported transparency gap, `-77` valid skip, `-66` item not covered in year), Policy Survey sentinels (`-100` refused, `-66` no applicable election, `-55` item not covered), rare EAC subtraction-residual negatives/concatenated ward-merge strings, and blank/unfiled strictly distinct. Reconcile `-88` to `0` only under auditable same-row accounting identities corroborated by numeric peers.
- **Preserve institutional context:** Retain substantive jurisdiction comment fields (`*_com`) alongside clean analytical values; comments routinely explain anomalies outright. Report non-reporting shares next to every published estimate.
- **Separate open statuses from final rejections & preserve partial-state scope:** On state mail/absentee feeds, never collapse cure-pending statuses into `is_rejected`, assign residual `returned - recorded` gaps to rejection, present a single-county feed (e.g., Washoe County NV) as a statewide figure, or replace unobserved/suppressed rejection counts with `0` instead of `NULL` (`bb17a02a`).

### Denominator, coverage & cross-cycle discipline

- **Subset & pairwise matching:** Every rate requires numerator ⊆ denominator computed on **pairwise-matched** rows (`0 <= N <= D`). Never compute `SUM(N)/SUM(D)` over mismatched jurisdiction sets; in BI-safe tables, emit numerator and denominator `NULL` together whenever either is missing, and never substitute unweighted county averages for voter-weighted aggregates.
- **Volume-weighted coverage gates:** Apply **OMB Statistical Policy Directive No. 2** (`80%` unit / `70%` item response triggers nonresponse bias analysis) and **MIT EPI** norms (`85%` completeness plus large-jurisdiction exception) measured against the **base denominator** (`reg_tot`, `prov_tot`—never a derived denominator like `reg_tot - reg_updt`) before publishing aggregate state rates. Always expose `coverage_share` and reporting unit counts alongside rates.
- **CVAP vintage & rate ceilings:** Use prior-year 1-year ACS state CVAP for state/national rates (`2019/2021/2023/2025` for `2020/2022/2024/2026` cycles) and 5-year ACS CVAP with MOEs for county/sub-county rates; exclude non-CVAP territories (`AS, GU, MP, VI`) cleanly rather than zero-filling. Pair `A1b/CVAP` (active) with `A1a/CVAP` (total) and show `F1a/CVAP` so North Dakota is never blank.
- **Cross-cycle instrument breaks:** Key longitudinal pipelines on descriptive time-series stems plus versioned crosswalks—never single-cycle item codes (`A3e` → `A3f` / `reg_updt`, `A4d` AVR split, 2022 `C9` mail rejections, and 2026 EAVS `EAC-2026-0001` moves). Version race/ethnicity schemas explicitly across **OMB SPD 15** (`spd15_1997` vs. `spd15_2024`, one combined question + MENA). Take the version from the survey's own papers, never from a year: the 2027 ACS was to switch, and [stays on the 1997 standard](https://www.reginfo.gov/public/do/PRAViewDocument?ref_nbr=202605-0607-002). A 5-year ACS/CVAP release that spans a switch mixes both, so harmonize enum tokens alongside concept URNs. Never silently concatenate mixed-standard tables (`functions/shared_race_list/function.json`).

### Geography as a bitemporal join spine (never string-slice FIPS)

- **Preserve full identifier strings:** Keep 2-, 5-, and 10-digit `FIPSCode` values as nullable strings (leading zeros intact—never auto-typed integers or CSV auto-casts).
- **Handle statutory exceptions explicitly:** Crosswalk CT's 169 towns at 10-digit COUSUB grain between legacy counties (`09001`–`09015`) and post-2022 Planning Regions (`09110`–`09190`). Map PLACE-coded IL independent city boards (6 cities in 2024 EAVS; up to 8 historically) and Kansas City MO via explicit override tables (`county_fips` never `FIPS[:5]`). Guard WI 5-digit MCDs (`State_Abbr != 'WI'`), ME townships (`answers/assets/maine_places.csv`), AK statewide rows, and synthetic/null pre-2022 FIPS. Use `IS NOT TRUE` for SQL exclusions over nullable keys so `NULL` rows (`AK`, `GA`, `RI`, `KCMO`) are never silently dropped.
- **Never infer scope from regex shortcuts:** Never classify `statewide` or single-office counties solely from FIPS length or trailing zeros. Measure join match rates and unmatched voter/population share before approving any merge, and use population/VAP-weighted block crosswalks—filtering 0-VAP uninhabited Census water/park slivers before classifying split geography (`2484ae1`, CA-47 `0647 = 0.9054`)—never equal splits or land-area weights.

### Closed-world validation & signal-vs-noise triage

- **Validate once at build time:** Run `ddk check`, `silver_odcs_gate.py`, and DocSpec rules during build, and verify survey checks catch planted synthetic mistakes via `scripts/run_check_tests.py` (scored on **pre-marking** denominators with stratified impact recall—never raw `caught / N` as a standalone quality score).
- **Keep secondary match tiers reachable:** In multi-tier matching SQL, decouple predicates so structural overlap cannot shadow valid tiers (`sources/survey_traded_rows.sql` keeps `is_near` and `is_namesake` independently reachable).
- **Investigate before quarantining or allowlisting:** Never silently drop, quarantine, or allowlist an audit failure without forensic signal-vs-noise RCA separating salvageable civic data (e.g., tidy schemas, banner-padded tables, sibling lookup manifests) from genuine duplicates or corrupt payloads.

---

## 3. Data Integrity, Provenance & Privacy

Obey the **3-Rule Data Integrity Mandate** (canonical text in [`README.md`](../README.md#show-the-data-and-show-where-it-is-inconsistent)): *(1)* show what was filed; *(2)* normalize freely, never change a value without explaining it; *(3)* don't build on an inconsistent number.

### Three-leg trust accounting

Track all three legs independently—no single checksum proves the others:

1. **Leg 1 — Upstream capture completeness:** Official publisher source URL, cycle/release pin, retrieval status, and retained refusal evidence (`403`, `by_hand: true`, missing state filings).
2. **Leg 2 — Typed-builder transcription fidelity:** Construct canonical frames via one typed builder or pre-validated schema—never `pd.DataFrame(hand_typed_dicts, columns=CONTRACT)`, which silently turns typoed keys into `NaN` and masks dropped 0-vote rows behind fallbacks. Verify cross-column accounting identities and pair adapter unit tests with one end-to-end runner + auditor test per source family.
3. **Leg 3 — Cryptographic seal & readback integrity:** Enforce `read.py:MIRROR_KEY_RE`, `publish.py:whole_answer` (avoiding DDK's 8 MiB truncation), SHA-256-bound `expected_changes.json` diff caps, `publish.py:unchecked_survey` clearance, ETag-guarded swaps, and consumer readback verification.

### Ontological ring, assertion & privacy isolation

- **Separate asserted, corrected, and derived claims:** Keep publisher `as-filed` records distinct from explained overrides (`answers/assets/upstream_errata.csv` tagged `basis=contradiction` vs. `basis=judgment`, `answers/assets/corrections.csv` joined via `erratum_id`, `answers/assets/table_corrections.csv` with `source`/`reason`, `answers/assets/doubtful_numbers.csv`) and derived metrics (`asserted: false` + replayable rules). Do not treat internal rule outputs as publisher filings.
- **No timeless `owl:sameAs` or hidden cycles:** Model jurisdiction renames, splits, and mergers (e.g., CT counties → Planning Regions, VA independent cities) as dated `ChangeEvent` crosswalks; model mutable/mutual canonical aliases as scoped symmetric connected components (never one-way replacement). Verify Tarjan SCC acyclicity on hierarchies and lineage graphs before publish.
- **Fail-closed PII & disclosure rings:** Keep public data separate from restricted/voter-level data across every boundary:
  - Ingestion: `read.py:PRIVATE` refuses voter-level columns unless reviewed in `not_personal` or restricted via `only_values`; Socrata requires server-side `group`.
  - Silver & enclave: `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE` (2-ring policy) and `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:assert_no_private_leaks` gate every upload and receipt.
  - Voter-derived counts: enforce `k >= 11` (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` and `tools/nc_mail_arrival/suppression.py:K_SUPPRESSION_THRESHOLD`) requiring base denominator `voters >= 11`, **2D primary + complementary suppression** (`count == 0` or `>= 11`), upper-tail retained-complement safety (`voters - count == 0` or `>= 11`), arrival-share inversion checks, and `ALL_SUPPRESSED` rollovers.
    For ballot methods, write one opaque token to disk for primary and complementary suppression and verify the rules with an independent attacker test that shares no suppression code. Require at least two hidden cells `S` with residual sum `R` satisfying `R - (|S| - 1) >= 11` whenever linear differences, a visible total (even when `n_pub == 0`), or counts, rates, and benchmark-agreement grades in other tables with the same group key reveal or bound that sum. For rounded `p`-decimal rates over unpublished or partial denominators `d <= N` beside visible parent `N` (where Farey uniqueness applies for `d < sqrt(10^p / 2)` and `m = 4` simultaneous rates leak `u = N - d` in `1..10` in 96.2%–99.0% of rows up to `N <= 10,000`), pair primary + rate-cascade + stratum complementary suppression with exact integer denominator search (closing `143 -> 0` NC leaks in `8545840`).
  - Edge feeds: project live wait-time telemetry through positive allowlist `site/src/normalize.ts:ALLOWED_TELEMETRY_KEYS`.

### Bitemporal & mirror hygiene

- **Event-derived `observed_at`:** Derive `observed_at` from filing period, release date, or manifest metadata—never wall-clock `now()` on remote streams, which silently drops historical relations under `as_of` cutoffs.
- **Inner-member mirror checks:** Outer ZIP SHA-256 alone misses re-zipped duplicates and mislabeled third-party folders. Inspect bounded headers, ZIP member CRC/SHA-256 (or canonical row digests), PDF titles, and PII risk before admitting mirror archives.
- **Offline build-prove-seal vs. hot serving:** Run schema/ODCS checks, cycle checks, index builds, and sealing once offline; serve immutable content-addressed artifacts read-only (SQLite `?mode=ro&immutable=1` or static `site/`).

---

## 4. Data Insights, Search & Serving (`site/` & Public Surfaces)

- **Never build insights on inconsistent numbers:** Exclude flagged contradictions from rates, totals, rankings, and `site/src/server/findings.ts:buildFindings`. Label unverified anomalies with `site/src/inconsistent.ts:UNUSUAL` (`"Unusual, not proven wrong"`), and render descriptions, warnings, and source provenance verbatim from `wording.json`, `columns.json`, `plain_words.json`, and `publishers.json` across both Express routes and static builds (`site/src/static/build.ts` → `dist/site/`).
- **Exact-pinned search & calibrated abstention:** In place/ZIP/topic lookup, pin **Stage-0 exact normalized matches** strictly above lexical/fuzzy/vector fusion (`Exact > RRF`), evaluate exact tokens before prefix wildcards, and keep out-of-domain/nonsense queries at **`0` false positives**. Never distort user queries with silent synonym expansion, parent averaging, or uncalibrated mixed score scales.
- **Prevent BI & inference traps:** Guard against ecological fallacy (county correlations ≠ individual disparities), Simpson's paradox, small-denominator noise (show CIs or minimum-N flags), and unweighted county averages. Display `coverage_share`, reporting count, and non-reporting (`-99`/`-88`) context next to every rate.
- **Adversarial defensibility in plain English:** Every chart (`site/src/client/components/Charts.tsx`), topic page (`site/src/client/pages/TopicPage.tsx`), and summary must simultaneously survive *(a)* DOJ/academic peer review, *(b)* hostile hearings or opposing counsel, and *(c)* a volunteer or journalist needing a **2-sentence plain-English takeaway**. Explicitly note any intentional divergence from published EAC PDF summary tables (e.g., within-state casewise deletion or errata handling).

---

## 5. Pre-Merge Data & Insights Checklist

- [ ] **Spine & Resource Bounds:** Change sits in the right `L0–L3` layer, streams in bounded shards/DuckDB memory limits, sniffs magic bytes before suffixes, and avoids `.to_pylist()` or `strict_mode=false` shortcuts.
- [ ] **Missingness & Denominators:** Sentinels (`-66/-77/-88/-99`) stay distinct from `0`; rates satisfy numerator ⊆ denominator on pairwise-matched rows with volume-weighted coverage (`OMB No. 2` / `MIT EPI`) and CVAP vintage disclosed.
- [ ] **Geography & Cross-Cycle Safety:** Full string FIPS preserved; CT Planning Regions, IL/MO city boards, WI MCDs, ME towns, and SPD 15 / EAVS 2024–2026 breaks handled via versioned crosswalks with measured match rates.
- [ ] **3-Leg Trust & Recovery:** Upstream capture (`403` preserved), typed-builder fidelity, and SHA-256/`if_match`/lineage seals hold; `--merge-live` proves zero globally lost raw sources and completion manifests guard `--resume`.
- [ ] **Privacy & Assertion Isolation:** `PRIVATE`, `pii_policy.py`, `assert_no_private_leaks`, 2D `k >= 11` disclosure closure, and `ALLOWED_TELEMETRY_KEYS` fail closed; `as-filed`, `corrections`, and `derived` claims stay separated with `basis` labels.
- [ ] **Insights & Search Honesty:** Inconsistent values excluded from findings/rates; `"Unusual, not proven wrong"` and catalog provenance render in both Express and static `site/`; exact lookup outranks fuzzy search with `0` nonsense false positives.
- [ ] **Plain-English Defensibility & Checks:** Two-sentence takeaway and EAC-divergence notes present; relevant `ddk check`, `silver_odcs_gate.py`, `run_check_tests.py`, and CI parity suites in [`TEST_PLANNING.md`](TEST_PLANNING.md) pass with zero leaks.
