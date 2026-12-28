# Graph Explorer Specialist Brief (`docs/context/graph-explorer.md`)

- **Owned paths:** `docs/context/graph-explorer.md` (read-only over public/Ring-0 `dad_data` data and code; routes edits via `tk` tickets tagged `graph-insights`)
- **Last verified commit:** `4e3222c` (2026-12-28)
- **Expert pod:** `expert-graph-explorer`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [ingestion.md](ingestion.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md)

## Mental Model

`expert-graph-explorer` builds ephemeral, non-PII `csr-v2` graph packs and sealed public `ServerArchive` bundles from Ring-0 `dad_data` assets into `$HOME/.cache/dad-data-graph-explorer/` using `fast-search` (`$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`, pure CPU NumPy/stdlib, zero MLX/GPU).
Waves 1–3 packed EAVS errata, ODCS contracts, `table_corrections.csv` crosswalks, `feeds.json`, `known_errors`/`office_errors`/`mart_9_vcu_jurisdictions` geo bridges, `eric_membership`, and `survey_odd_states`; Wave 4 packed the full `answers/` SQL + contract + guard-primitive + join-key + live-errata lineage graph across Wave 3's landed `answers/tables/` fixes and `mart_6`/`mart_8`/`mart_9` seams at `4e3222c`.
All four waves share one continuous peek-proof online FDR session (`InteractiveRadarSession`, lossless `to_dict()` / `from_dict()` state persisted across waves at `SupFDR <= 0.10`, now at Step 12 with `k*=12` and `remaining_gamma_mass=49/320`).
Every unverified anomaly stays labeled `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) until checked against primary filings or live Parquets (`basis=contradiction` vs. `basis=judgment`).
Verified leads ship as deduplicated `open` `tk` tickets tagged `graph-insights` with standalone DuckDB/SQL/Python witnesses plus the `InteractiveRadarSession` FDR receipt routed to owning pods; no binary packs, `.tickets/`, Ring-1 PII, or sub-`k=11` cells ever enter git or packs.

## Architecture & Key Anchors

### `dad_data` Read Surfaces & Handoff Anchors

- `project.ddk.json`, `sources.odps.json`, `sources/*.json`, `sources/*.sql`, & `shared/*.json` — ODCS source contracts, shared definitions, `sources/survey_odd_states.sql`, `sources/law_in_force_events.json`, and `sources/purcell_litigation_cases.json`.
- `answers/tables/known_errors.sql`, `answers/tables/office_errors.sql`, `answers/tables/county_errors.sql`, `answers/tables/state_errors.sql`, `answers/tables/town_offices.sql`, `answers/tables/county_rows.sql`, & `answers/tables/county_totals.sql` — errata placement and statewide/county/office error tables feeding downstream marts.
- `answers/tables/county_election_budgets_harmonized.sql`, `answers/tables/election_budgets.sql`, `answers/tables/election_costs_study.sql`, `answers/tables/mart_6_governance_finance_shocks.sql`, `answers/tables/district_rates.sql`, `answers/tables/mart_8_cd_rollups_cvr_forensics.sql`, `answers/tables/mart_9_vcu_jurisdictions.sql`, `answers/tables/mail_ballot_totals.sql`, `answers/tables/mail_lifecycle_funnel_7state.sql`, & `answers/tables/county_polling_places.sql` — Wave 3–4 guarded answer tables and `mart_6`/`mart_8`/`mart_9` seams.
- `answers/contracts/`, `answers/sources.json`, `answers.ddk.json`, `answers.py:given_reasons`, `answers.py:unused_reasons`, & `answers/checked_answers.csv` — 35 answer contracts (including `mart_6_governance_finance_shocks.json`, `mart_8_cd_rollups_cvr_forensics.json`, `mart_9_vcu_jurisdictions.json`, `county_election_budgets_harmonized.json`), 159 logical sources, and quality-rule exemptions.
- `answers/assets/{doubtful_numbers,corrections,upstream_errata,table_corrections,state_files,check_tests,maine_places}.csv` — public Ring-0 audit trails, overrides, and verification ledgers.
- `site/src/data/{table_corrections.csv,feeds.json,eric_membership_timeline.csv}`, `site/src/server/table-corrections.ts:correctTable`, `site/src/server/held-back.ts:heldBackForOffice`, `site/src/server/data-service.ts:readOffices`, `site/src/normalize.ts:resolveFeedUrl`, & `site/src/inconsistent.ts:UNUSUAL` — site overlays, feed configs, holdback matchers, and required uncertainty label.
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

1. **Wave 1 (`wave1/`, `e69e15d`, `packId=sha256:ecd462dc90c8aa872b1fb14a427cd2c5c7cf4594172e975153fc76d90b556224`):** 10 node tables (18,032 nodes), 15 predicates (97,631 directed / 75,396 current undirected); Steps 1–5 (`k*=5`, `spent=2/5`, `rem=3/5`).
2. **Wave 2 (`wave2/`, `bbbd69b`, `packId=sha256:6088b74a1dc927c3cfa5eccdca91b7146aca668c3724499325c741cbc1f0a881`):** 10 node tables (8,391 nodes), 25 predicates (17,150 directed / 16,794 current undirected); Steps 6–9 (`k*=9`, `spent=18/25`, `rem=7/25`).
3. **Wave 3 (`wave3/`, `2054293`, `packId=sha256:729e75d62f3c622eb0beca42a4a575858f540a0807d62f9e44e8d3a04d7d85b6`):** 9 node tables (21,368 nodes), 15 predicates (152,044 directed / 104,025 current undirected); Steps 10–11 (`k*=11`, `spent=33/40`, `rem=7/40`).
4. **Wave 4 (`wave4/`, `4e3222c`, `packId=sha256:5f2e5ed0871b41b345d203205dce59f6d7c823e8457328a7ee8b04eebebcd714`):** 9 node tables (6,496 nodes: 127 answer tables, 159 sources, 35 contracts, 917 columns, 37 guard primitives, 14 join keys, 304 contract rules, 4,620 errata/routed cohorts, 283 catalog entries), 16 predicates (10,644 directed / 10,621 current undirected) across Wave 3 landed `answers/` and `mart_6`/`mart_8`/`mart_9` seams. Resumed via `InteractiveRadarSession.from_dict(w3["ebh_session_state"])` and ran pre-registered Step 12 `w4_lens1_answers_mart689_guards_lineage` (`n=280`, `B_t=118 <= 127`, `power_feasible=True`, `e=77.793`, `REJECTED`).
5. **Cumulative FDR state (`wave4/fdr_receipt.json`):** `mode=donation_online_ebh`, `delta=1/10`, `horizon_T=10`, `max_bc_replicas=127`, `total_steps=12`, `k*=12`, `spent_gamma_mass=271/320`, `remaining_gamma_mass=49/320` (geometric tail active; lossless `ebh_session_state` & `elond_session_state` persisted via `to_dict()`).

### Five Exploration Lenses

| Lens | Primary `fast-search` / `fast_search` Tools | `dad_data` Target & Output |
| --- | --- | --- |
| 1. Contradiction cycles & overlaps | `explore cut`, `graph four-cycle`, `localize_hodge_cyclic_knots` | Overlapping `doubtful_numbers.csv`/`corrections.csv` (`sege0dd-il74`), `table_corrections.csv` drift, ME swapped town codes |
| 2. Voting & turnout irregularities | `graph radar`, `detect_temporal_bursts`, `explore ablate` | Turnout/baseline swings (`sources/midterm_votes.csv`) & `survey_odd_states.sql` readings |
| 3. Data quality & guard parity | `explore macro`, `rank_disguised_dense_cores`, `plane_g.scout_missing_links` | Missing `state_errors`/`county_errors`/`office_errors` guards across `county_election_budgets_harmonized`, `mart_6`, `mart_9`; `checked_answers.csv` Cartesian blind spots |
| 4. Relationships & missing links | `plane_g.scout_missing_links`, `explore bridge`, `graph cte`, `graph sparql` | `office_errors` `canonical_geo_id` drop (421 WI/IL/ME office-years), source-to-answer schema loss |
| 5. Candidate insights & witnesses | `InsightCard`, `export_audit_queries`, DuckDB/Python witnesses | Standalone witness + FDR receipt filed via `tk` (`graph-insights`) to owning pods |

## Invariants & Gotchas

- **Never accuse fraud or overclaim:** Every unverified anomaly stays `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) paired with a reproducible witness query until primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`.
- **Peek-proof FDR control:** Pre-register lenses, check `ebh.plan_next_step(m_probes=...)` (`F_{t-1}`-predictable) before touching graph data, and resume from `$HOME/.cache/dad-data-graph-explorer/wave4/fdr_receipt.json` (`InteractiveRadarSession.from_dict(receipt["ebh_session_state"])`) so wave-to-wave `SupFDR <= 0.10` holds without peeking or retrying `B_t`.
- **Fail-closed PII & `k >= 11` isolation:** Build graph packs ONLY over public Ring-0 / aggregate tables. Never ingest Ring-1 voter PII (`read.py:PRIVATE`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`) or sub-`k=11` cells (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K`).
- **Preserve missingness semantics:** Never coerce `-88`/`-99`/`-77`/`-66` sentinels to `0` when building pack inputs; collapsed sentinels fabricate dense "zero-activity" communities and spurious radar spikes.
- **Verify outliers against live tests & corrections before filing (Waves 2–4 negative controls):**
  - Wave 4: `answers/tables/mail_ballot_totals.sql` coalescing unfiled (`-88`/`NULL`) FL envelope subcolumns to `0.0` when `NOT envelope_blanked` is intentionally asserted by `tests/test_answer_guards.py` (Alachua FL `unfiled_nulls`); `WI_2008_MAIL_RET_REJ_COLUMN_SWAP` has 72 county row blanks under sibling `WI_2008_MAIL_REJECTED_WRONG_ITEM`/`WI_2008_MAIL_RETURNED_WRONG_ITEM` in `answers/assets/corrections.csv`, and 6 `REMOV_EXCEEDS_REGIST`/`REGIST_DROP` errata carry sibling `corrections.csv` blanks; `answers/tables/precinct_areas.sql` already filters `precinct_quality WHERE status = 'PASS'`.
  - Wave 3: `functions/eric_membership/eric_membership_timeline.csv` vs. `site/src/data/eric_membership_timeline.csv` MN join date yields identical `derive_eric_cycle_membership` outputs across 2012–2026; all 159 `fits_its_year.*` rules in `sources/survey_answers.csv` map cleanly to `sources/survey_odd_states.sql`; `answers/tables/known_errors.sql` produces 0 invalid counties and removes all 10 falsely escalated WI/ME statewide cycles (`sege0dd-0b4r` closed).
  - Wave 2: `la_county_ca` numeric `wait_minutes=61` is intentionally tested in `tools/wait_time_poller/test/poller.test.ts`; the 3 Tenex feeds on `2024-11-05` are overridden by D1 `election_calendar`; `answers/tables/state_audit_budgets.sql` already excludes Kitsap (`53035`) and Klickitat (`53039`, `Year >= 2023`).
- **Verified `fast-search` packing & Python API gotchas (Waves 1–4):**
  - `ddk-pack graph` requires `nodes.jsonl` entries with `{"node_id", "node_index", "key": [...]}` and `edges.jsonl` entries with `{"source", "target", "predicate", "start_year", "end_year", "conflict", "asserted", "weight_q16"}` (half-open `[start_year, end_year)`), and writes `graph_manifest.json` while `graph pack-atlas` / `pack-parquet` expect `graph_meta.json` alongside `graph.bin`.
  - `pack-parquet` requires `source_id` + `member_key` per JSONL doc and fails closed if a prior `archive-seal.json` exists at the same `release_seq`; `ServerArchiveReader.external_ids` prepends `<source_id>:` to `member_key`.
  - `extract_simple_current_undirected` returns `SimpleUndirectedGraph` with `.n` / `.m` (not `.num_nodes`/`.num_edges`); `SessionStepResult` uses `.rejected_now`; `graph four-cycle --predicates` expects integer predicate IDs; `scout_missing_links(plane_g, graph, lens_nodes, k=N)` returns candidates with `.u`/`.v`.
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
| Wave 1–4 input scope | Public repo-tracked CSV/JSON/SQL contracts, guard primitives, & live errata when `out/` is absent | Blocking exploration on unbuilt `out/` Parquet — delays structural/guard/crosswalk audits | `answers/tables/` · `answers/contracts/` · `answers/assets/` |
| Statistical discipline | Continuous wave-to-wave `InteractiveRadarSession` (`to_dict()` / `from_dict()`) + `"Unusual, not proven wrong"` | Resetting FDR budget per wave or fraud wording — invalidates `SupFDR` control and violates 3-Rule Mandate | `site/src/inconsistent.ts:UNUSUAL` · [DATA_GUIDELINES.md](../DATA_GUIDELINES.md) §4 |
| Deduplication & ownership | Public Ring-0 (`k >= 11`) read-only exploration filing deduplicated `graph-insights` `tk` tickets (or corroborating sibling tickets like `sesw4dd-osni`) | Ring-1 voter ingestion, duplicate tickets, or direct cross-pod edits — risks leaks, ticket sprawl, and ownership collisions | `read.py:PRIVATE` · [SWARM_MISSION.md](SWARM_MISSION.md) §2 |

## Refactor Backlog

- **Wave 4 filed & corroborated `graph-insights` tickets (routed to owning pods):**
  - `segewfdd-fsyz` (`expert-answers`, P1, linked `seh0dd-ys4h`, `sea7dd-9y34`): Join `answers/tables/state_errors.sql` and `answers/tables/county_errors.sql` in `answers/tables/county_election_budgets_harmonized.sql` so unblanked turnout/registration errata (`NY`/`MD`/`WI`/`MA` 2006, `IL` `17083`/`17145`, `NJ` `34021`/`34029`/`34031`) cannot poison 4-year per-ballot/per-voter spending, and accept valid signed CA negative GAAP capital credits (`2016|CA|06081 -$3,836`) in `cycle4_capital_spend_usd` instead of dropping them via `capital >= 0`.
  - `sesw4dd-osni` (`expert-answers`, P1, corroborated with Wave 4 Step 12 FDR receipt): Added 2 verified catches to `expert-steal`'s `answers/tables/mart_9_vcu_jurisdictions.sql` guard ticket — scope `answers/tables/county_errors.sql:7` `pollworker_swap` to `is_whole_county` + expose `pollworker_swap` on `answers/tables/office_errors.sql`, and enforce the `< 2%` in-person regime and `pworker_tot <= 5 & > 5,000` outlier guards promised by `answers/contracts/mart_9_vcu_jurisdictions.json`.
- **Wave 1–3 open / in-progress `graph-insights` tickets (tracking; `sege0dd-0b4r` closed on `82c0309`):**
  - `segewfdd-3e9z` (`expert-answers`, P1, `in_progress`): Key `answers/tables/office_errors.sql` and `answers/tables/mart_9_vcu_jurisdictions.sql` on `canonical_geo_id` (421 WI/IL/ME local office-years).
  - `segewfdd-o2nr` (`expert-quality-publish`, P2, `in_progress`): Replace swapped ME 2008 Old Town raw code `2303155085 -> 2301955225` in `answers/assets/upstream_errata.csv`.
  - `sege0dd-il74` (`expert-quality-publish`, P1, `in_progress`): Prune 5 `answers/assets/doubtful_numbers.csv` overlaps with `answers/assets/corrections.csv` + align 2 unmasked provisional errata.
  - `segewfdd-wgy4` (`expert-answers`, P1, `open`), `segewfdd-f90l` (`expert-ingestion`, P1, `open`), `segewfdd-yw43` (`expert-answers`, P2, `open`), `sege0dd-vnc0` (`expert-site`, P2, `open`), `sege0dd-2vca` (`expert-quality-publish`, P2, `open`).
- **Wave 5 expansion (once `out/` Parquet tables are built):** Resume `InteractiveRadarSession.from_dict()` from `wave4/fdr_receipt.json` (`remaining_gamma_mass=49/320`, check `ebh.plan_next_step(m_probes=2)` for `B_t <= 127` feasibility in geometric tail) over built Ring-0 `answers/` Parquet marts and audit the 2024 `mail_rej_oth1..4` 27x temporal burst.
