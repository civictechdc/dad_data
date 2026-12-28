# Graph Explorer Specialist Brief (`docs/context/graph-explorer.md`)

- **Owned paths:** `docs/context/graph-explorer.md` (read-only over public/Ring-0 `dad_data` data and code; routes edits via `tk` tickets tagged `graph-insights`)
- **Last verified commit:** `2054293` (2026-12-28)
- **Expert pod:** `expert-graph-explorer`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [ingestion.md](ingestion.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md)

## Mental Model

`expert-graph-explorer` builds ephemeral, non-PII `csr-v2` graph packs and sealed public `ServerArchive` bundles from Ring-0 `dad_data` assets into `$HOME/.cache/dad-data-graph-explorer/` using `fast-search` (`$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`, pure CPU NumPy/stdlib, zero MLX/GPU).
Wave 1 packed EAVS errata, corrections, doubtful numbers, and county/feed bridges; Wave 2 packed ODCS contracts, `table_corrections.csv` crosswalks, `feeds.json`, and quality-evidence lineage; Wave 3 packed Wave 2 landed outputs (`answers/tables/{known_errors,office_errors,county_errors,state_errors,mart_9_vcu_jurisdictions}.sql`, `functions/eric_membership/{rules.py,eric_membership_timeline.csv}`, `sources/survey_odd_states.sql`) alongside live `upstream_errata.csv`, `corrections.csv`, `doubtful_numbers.csv`, and `sources/survey_answers.csv`.
All three waves share one continuous peek-proof online FDR session (`InteractiveRadarSession`, lossless `to_dict()` / `from_dict()` state persisted across waves at `SupFDR <= 0.10`).
Every unverified anomaly stays labeled `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) until checked against primary filings or live Parquets (`basis=contradiction` vs. `basis=judgment`).
Verified leads ship as `open` `tk` tickets tagged `graph-insights` with standalone DuckDB/SQL/Python witnesses plus the `InteractiveRadarSession` FDR receipt routed to owning pods; no binary packs, `.tickets/`, Ring-1 PII, or sub-`k=11` cells ever enter git or packs.

## Architecture & Key Anchors

### `dad_data` Read Surfaces & Handoff Anchors

- `project.ddk.json`, `sources.odps.json`, `sources/*.json`, `sources/*.sql`, & `shared/*.json` — 215 ODCS source contracts, 28 shared definitions, `sources/survey_odd_states.sql`, `sources/law_in_force_events.json`, and `sources/purcell_litigation_cases.json`.
- `functions/eric_membership/rules.py:derive_eric_cycle_membership` & `functions/eric_membership/eric_membership_timeline.csv` — native DDK bitemporal ERIC timeline (vs. `site/src/data/eric_membership_timeline.csv`).
- `answers/tables/known_errors.sql`, `answers/tables/office_errors.sql`, `answers/tables/county_errors.sql`, `answers/tables/state_errors.sql`, `answers/tables/town_offices.sql`, & `answers/tables/mart_9_vcu_jurisdictions.sql` — Wave 2 landed errata routing across statewide, county, and municipal/VCU grains.
- `answers/contracts/`, `answers/sources.json`, `answers.ddk.json`, `answers.py:given_reasons`, `answers.py:unused_reasons`, & `answers/checked_answers.csv` — 35 answer contracts, 159 logical sources, and 159 quality-rule exemptions (660 exploded tuples).
- `answers/assets/{doubtful_numbers,corrections,upstream_errata,table_corrections,state_files,check_tests,maine_places}.csv` — public Ring-0 audit trails, overrides, and verification ledgers.
- `site/src/data/{table_corrections.csv,feeds.json,eric_membership_timeline.csv}`, `site/src/server/table-corrections.ts:correctTable`, `site/src/server/held-back.ts:heldBackForOffice`, `site/src/server/data-service.ts:readOffices`, `site/src/normalize.ts:resolveFeedUrl`, & `site/src/inconsistent.ts:UNUSUAL` — site overlays, 34 wait-time feed configs, holdback matchers, and required uncertainty label.
- `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`, `read.py:PRIVATE`, & `tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` — fail-closed Ring-0/non-PII and `k >= 11` gates defining admissible graph inputs.

### Verified `fast-search` CLI Flags & Python APIs (Pure CPU, `$HOME/Work/fast-silicon/.venv/bin/fast-search`)

- **Pack `csr-v2` + `FSGX0001` + `FSMA0001`:** `fast-search ddk-pack graph --spec <spec.json> --nodes <nodes.jsonl> --edges <edges.jsonl> --out <graph_dir> --emit-fsgx --audience-scope public --auto-build-macro-atlas`.
- **Pack `FSGA0001` SurpriseAtlas:** `fast-search graph pack-atlas <graph_dir>/graph.bin <out.fsga> --include-triples --node-id-space canonical_doc --json`.
- **Seal public `ServerArchive` / attach graph:** `fast-search pack-parquet <manifest.json> --out <archive_dir> --graph-path <graph_dir>/graph.bin --surprise-atlas-path <out.fsga> --macro-atlas-path <graph_dir>/macro_atlas.fsma --graph-ext-meta-path <graph_dir>/graph_ext_meta.fsgx --lexical-mode fsbm2 --exact-mode fsek2`.
- **Explore & radar CLI:** `fast-search explore <archive_dir> macro [--top-k N] [--sort-by surprise|curl|curl_per_edge|conflict|bridge|temporal_burst|k_core|density|size] [--json]`; `fast-search graph radar <archive_dir> [--seed-ids CSV] [--top-k N] [--as-of Y] [--probes P] [--json]`; `fast-search explore <archive_dir> cut|bridge|ablate ... [--json]`.
- **Structural queries:** `fast-search graph four-cycle <archive_dir> --predicates P1 P2 [P3 P4] [--directions fwd|inv|undir x4] [--pattern-kind butterfly|bipartite|directed] [--limit N] [--canonical-dedup] [--json]`; `fast-search graph sparql <archive_dir> --triples JSON [--soft]`; `fast-search graph cte <archive_dir> --source S --target T`.
- **Verified Python APIs (`$HOME/Work/fast-silicon/.venv/bin/python`):** `fast_search.server_archive.ServerArchiveReader.open`; `fast_search.plane_g.{PlaneGIndex.build, scout_missing_links}`; `fast_search.graph_density.{extract_simple_current_undirected, scan_directory_churn, detect_temporal_bursts, rank_disguised_dense_cores, solve_hodge_jacobi_pcg, localize_hodge_cyclic_knots}`; `fast_search.graph_session.{InteractiveRadarSession, DonationOnlineEBHState, DonationELONDState}`; `fast_search.surprise_radar.{SurpriseRadar, export_audit_queries}`.

### Public/Ring-0 Pack Recipes & Cumulative FDR Ledger (Out-of-Repo Cache Only)

Store all inputs, packs, and receipts strictly under `$HOME/.cache/dad-data-graph-explorer/` (never inside git):

1. **Wave 1 (`wave1/`, commit `e69e15d`, `packId=sha256:ecd462dc90c8aa872b1fb14a427cd2c5c7cf4594172e975153fc76d90b556224`):** 10 node tables (18,032 nodes), 15 predicates (97,631 directed / 75,396 current undirected edges); Steps 1–5 (`k*=5`, `spent_gamma=2/5`, `rem_gamma=3/5`).
2. **Wave 2 (`wave2/`, commit `bbbd69b`, `packId=sha256:6088b74a1dc927c3cfa5eccdca91b7146aca668c3724499325c741cbc1f0a881`):** 10 node tables (8,391 nodes), 25 predicates (17,150 directed / 16,794 current undirected edges); Steps 6–9 (`k*=9`, `spent_gamma=18/25`, `rem_gamma=7/25`).
3. **Wave 3 (`wave3/`, commit `2054293`, `packId=sha256:729e75d62f3c622eb0beca42a4a575858f540a0807d62f9e44e8d3a04d7d85b6`):** 9 node tables (21,368 nodes), 15 predicates (152,044 directed / 104,025 current undirected edges) over Wave 2 landed `known_errors`/`office_errors`/`mart_9_vcu_jurisdictions` geo bridges, `eric_membership` timeline parity, `survey_odd_states` readings, and `doubtful_numbers.csv` overlaps. Resumed directly via `InteractiveRadarSession.from_dict(w2["ebh_session_state"])` and ran Steps 10–11 (`w3_lens1_known_office_errors_bridges` `B_t=39`, `e=13.33`, `REJECTED`; `w3_lens2_eric_odd_states_doubtful` `B_t=113`, `e=36.79`, `REJECTED`).
4. **Cumulative FDR state (`wave3/fdr_receipt.json`):** `mode=donation_online_ebh`, `delta=1/10`, `horizon_T=10`, `max_bc_replicas=127`, `total_steps=11`, `k*=11`, `spent_gamma_mass=33/40`, `remaining_gamma_mass=7/40` (geometric tail active; lossless `ebh_session_state` & `elond_session_state` persisted via `to_dict()`).

### Five Exploration Lenses

| Lens | Primary `fast-search` / `fast_search` Tools | `dad_data` Target & Output |
| --- | --- | --- |
| 1. Contradiction cycles & overlaps | `explore cut`, `graph four-cycle`, `localize_hodge_cyclic_knots` | Overlapping `doubtful_numbers.csv` / `corrections.csv` cells (`sege0dd-il74`), `table_corrections.csv` crosswalk drift, ME swapped town codes |
| 2. Voting & turnout irregularities | `graph radar`, `detect_temporal_bursts`, `explore ablate` | Turnout/baseline swings (`sources/midterm_votes.csv`) & `survey_odd_states.sql` readings |
| 3. Data quality & non-reporting | `explore macro`, `rank_disguised_dense_cores`, `scan_directory_churn` | Clustered errata/non-reporting cohorts, `checked_answers.csv` Cartesian blind spots, 2024 `mail_rej_oth*` burst |
| 4. Relationships & missing links | `plane_g.scout_missing_links`, `explore bridge`, `graph cte`, `graph sparql` | `office_errors` `canonical_geo_id` drop (421 WI/IL/ME office-years), source-to-answer schema loss |
| 5. Candidate insights & witnesses | `InsightCard`, `export_audit_queries`, DuckDB/Python witnesses | Standalone witness + FDR receipt filed via `tk` (`graph-insights`) to owning pods |

## Invariants & Gotchas

- **Never accuse fraud or overclaim:** Every unverified anomaly stays `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) paired with a reproducible witness query until primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`.
- **Peek-proof FDR control:** Pre-register lenses and resume iterative exploration from `$HOME/.cache/dad-data-graph-explorer/wave3/fdr_receipt.json` (`InteractiveRadarSession.from_dict(receipt["ebh_session_state"])`) so wave-to-wave `SupFDR <= 0.10` holds without peeking or retrying `B_t`.
- **Fail-closed PII & `k >= 11` isolation:** Build graph packs ONLY over public Ring-0 / aggregate tables. Never ingest Ring-1 voter PII (`read.py:PRIVATE`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`) or sub-`k=11` cells (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K`).
- **Preserve missingness semantics:** Never coerce `-88`/`-99`/`-77`/`-66` sentinels to `0` when building pack inputs; collapsed sentinels fabricate dense "zero-activity" communities and spurious radar spikes.
- **Verify outliers against tests & live behavior before filing (Waves 2–3 negative controls):**
  - Wave 3: `functions/eric_membership/eric_membership_timeline.csv:12` (`MN` `join_date=2014-08-01`) vs. `site/src/data/eric_membership_timeline.csv:12` (`2014-09-01`, asserted in `site/src/server/lawsuits.test.ts:100`) yields identical `derive_eric_cycle_membership` outputs across all 2012–2026 cycles (zero analytical drift; cosmetic 1-month label diff only); all 159 `fits_its_year.*` rules in `sources/survey_answers.csv` map cleanly to `sources/survey_odd_states.sql` readings with 0 orphans; `answers/tables/known_errors.sql` produces 0 invalid counties (`county_errors.sql` vs. `county_districts.csv`), 0 dropped empty-places errata, and removes all 10 falsely escalated WI/ME statewide cycles (`sege0dd-0b4r` closed).
  - Wave 2: `la_county_ca` numeric `wait_minutes=61` is intentionally tested in `tools/wait_time_poller/test/poller.test.ts`; the 3 Tenex feeds on `default_election_date="2024-11-05"` reflect last verified HTTP 200 cycles overridden by D1 `election_calendar`; `answers/tables/state_audit_budgets.sql` already excludes Kitsap (`53035`) and Klickitat (`53039`, `Year >= 2023`).
- **Verified `fast-search` packing & Python API gotchas (Waves 1–3):**
  - `ddk-pack graph` requires half-open `[start_year, end_year)` intervals and writes `graph_manifest.json`, whereas `graph pack-atlas` and `pack-parquet` expect `graph_meta.json` alongside `graph.bin` (copy inside cache dir only).
  - `pack-parquet` requires `source_id` + `member_key` per JSONL doc and fails closed if a prior `archive-seal.json` exists at the same `release_seq`; `ServerArchiveReader.external_ids` prepends `<source_id>:` to `member_key`.
  - `SessionStepResult` exposes `rejected_now` (not `currently_rejected`), `rank_disguised_dense_cores` returns global node IDs in `core["nodes"]`, and `scout_missing_links(plane_g, graph, lens_nodes, k=N)` returns candidates with `.u`/`.v`.
- **Out-of-repo cache & zero leaks:** Store all packs/receipts in `$HOME/.cache/dad-data-graph-explorer/`; never commit binaries, `.tickets/`, or literal home paths/tilde shortcuts.

## DI Seams & Test Surface

- **External CLI boundary:** Invoke `$HOME/Work/fast-silicon/.venv/bin/fast-search` (or `PATH`) with cache `$HOME/.cache/dad-data-graph-explorer/`; do not add `fast-search` or NumPy to `dad_data`'s `pyproject.toml`.
- **Witness-first handoff:** Every `graph-insights` `tk` ticket carries a standalone DuckDB/SQL/Python witness query runnable directly on `dad_data` (zero graph-pack dependency) plus the `InteractiveRadarSession` FDR receipt, written to shared `TICKETS_DIR="$HOME/Work/dad_data/.tickets"`.
- **Verification commands:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data"`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Package placement | External CLI/library (`$HOME/Work/fast-silicon/.venv/bin/fast-search`) | Vendoring `fast-search` into `dad_data` `pyproject.toml` — bloats CI dependencies and blurs repo boundaries | `pyproject.toml` |
| Artifact storage | Out-of-repo cache in `$HOME/.cache/dad-data-graph-explorer/` | Committing `csr-v2` / `FSGA0001` / `FSMA0001` packs — pollutes git history with regenerable binaries | [DOC_STANDARD.md](../DOC_STANDARD.md) §2 |
| Wave 1–3 input scope | Public repo-tracked CSV/JSON/SQL contracts & landed Wave 2 outputs when `out/` is absent | Blocking exploration on unbuilt `out/` Parquet — delays structural/crosswalk audits | `answers/tables/` · `answers/assets/` · `sources/` |
| Statistical discipline | Continuous wave-to-wave `InteractiveRadarSession` (`to_dict()` / `from_dict()`) + `"Unusual, not proven wrong"` | Resetting FDR budget per wave or fraud wording — invalidates `SupFDR` control and violates 3-Rule Mandate | `site/src/inconsistent.ts:UNUSUAL` · [DATA_GUIDELINES.md](../DATA_GUIDELINES.md) §4 |
| Privacy & ownership | Public Ring-0 (`k >= 11`) read-only exploration filing `graph-insights` `tk` tickets | Ring-1 voter ingestion or direct cross-pod edits — risks re-identification and breaks disjoint pod ownership | `read.py:PRIVATE` · [SWARM_MISSION.md](SWARM_MISSION.md) §2 |

## Refactor Backlog

- **Wave 3 filed `graph-insights` tickets (routed to owning pods):**
  - `segewfdd-3e9z` (`expert-answers`, P1, linked `sege0dd-0b4r`): Key `answers/tables/office_errors.sql` and `answers/tables/mart_9_vcu_jurisdictions.sql` join on `canonical_geo_id` (not `fips_10_digit`) so 421 non-10-digit local office-years (408 `WI_*`, 7 `IL_BOARD_*`, 6 `ME_NAME_*`) receive `has_upstream_errata_flag=TRUE`.
  - `segewfdd-o2nr` (`expert-quality-publish`, P2, linked `sege0dd-0b4r`): Replace raw swapped code `2303155085` with canonical `2301955225` (Old Town, Penobscot County) in `answers/assets/upstream_errata.csv` for `ME_2008_MAIL_VOTERS_MISSING_SMALL_OFFICES` and `ME_2008_ALL_VOTERS_ON_ELECTION_DAY` so 2008 York County (`23031`) is not falsely flagged in `county_errors`.
- **Wave 1–2 open `graph-insights` tickets (tracking; `sege0dd-0b4r` closed on `82c0309`):**
  - `sege0dd-il74` (`expert-quality-publish`, P1, re-verified at `2054293` with exact lines `L28/L32/L63/L74/L79` in `answers/assets/doubtful_numbers.csv` <-> `L23370/L25216/L34195/L34237/L5286` in `answers/assets/corrections.csv` + `L4/L5` unmasked provisional errata in `upstream_errata.csv`, 0 `sources/survey_answers.csv` matches).
  - `segewfdd-wgy4` (`expert-answers`, P1, linked `sej3dd-itpt`): `site/src/data/table_corrections.csv` vs. `answers/assets/table_corrections.csv` law-in-force & WA budget crosswalk drift.
  - `segewfdd-f90l` (`expert-ingestion`, P1, linked `seeufdd-dz38`): 18 site-required & `table_corrections.csv` columns omitted by `sources/law_in_force_events.json` & `sources/purcell_litigation_cases.{json,sql}`.
  - `segewfdd-yw43` (`expert-answers`, P2): `answers.py:unused_reasons` marginal diff blind spot + 20 invalid Cartesian pairs in `answers/checked_answers.csv`.
  - `sege0dd-vnc0` (`expert-site`, P2): Literal `'NA'` `FIPSCode` collision in `site/src/server/held-back.ts:heldBackForOffice` & `site/src/server/data-service.ts:readOffices`.
  - `sege0dd-2vca` (`expert-quality-publish`, P2): `sources/midterm_votes.csv` unopposed 2014 AL U.S. Senate baseline & 3 missing county-years.
- **Wave 4 expansion (once `out/` Parquet tables are built):** Resume `InteractiveRadarSession.from_dict()` from `wave3/fdr_receipt.json` (`remaining_gamma_mass=7/40`) over built Ring-0 `answers/` Parquet marts and audit the 2024 `mail_rej_oth1..4` 27x temporal burst.
