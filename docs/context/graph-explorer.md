# Graph Explorer Specialist Brief (`docs/context/graph-explorer.md`)

- **Owned paths:** `docs/context/graph-explorer.md` (read-only over public/Ring-0 `dad_data` data and code; routes edits via `tk` tickets tagged `graph-insights`)
- **Last verified commit:** `bbbd69b` (2026-12-28)
- **Expert pod:** `expert-graph-explorer`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [ingestion.md](ingestion.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md)

## Mental Model

`expert-graph-explorer` builds ephemeral, non-PII `csr-v2` graph packs and sealed public `ServerArchive` bundles from Ring-0 `dad_data` assets into `$HOME/.cache/dad-data-graph-explorer/` using `fast-search` (`$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`, pure CPU NumPy/stdlib, zero MLX/GPU).
Wave 1 packed federal-survey errata, corrections, doubtful numbers, and county/feed bridges; Wave 2 packed the public contract, crosswalk, feed-registry, and quality-evidence graph (`sources/*.{json,sql}`, `shared/*.json`, `project.ddk.json`, `answers/sources.json`, `answers/tables/*`, `answers/contracts/*`, `answers/checked_answers.csv`, `site/src/data/{table_corrections.csv,feeds.json,county_districts.csv}`, `answers/assets/{table_corrections,state_files,check_tests}.csv`, `catalog.json`).
It runs pre-registered lenses across five domains — contradiction cycles, turnout/registration irregularities, quality/non-reporting clusters, schema/lineage missing links, and county/feed bridges — under continuous peek-proof online FDR control (`InteractiveRadarSession`, persisted with lossless `to_dict()` state across waves).
Every unverified anomaly stays labeled `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) until checked against primary filings or live Parquets (`basis=contradiction` vs. `basis=judgment`).
Verified leads ship as `open` `tk` tickets tagged `graph-insights` with standalone DuckDB/SQL/Python witnesses plus the `InteractiveRadarSession` FDR receipt routed to owning pods; no binary packs, `.tickets/`, Ring-1 PII, or sub-`k=11` cells ever enter git or packs.

## Architecture & Key Anchors

### `dad_data` Read Surfaces & Handoff Anchors

- `project.ddk.json`, `sources.odps.json`, `sources/*.json`, `sources/*.sql`, & `shared/*.json` — 215 ODCS source contracts, 28 shared column definitions, and build-time join/SQL lineage (`sources/law_in_force_events.json`, `sources/purcell_litigation_cases.json`).
- `answers/contracts/`, `answers/sources.json`, `answers/tables/*.sql`, & `answers.ddk.json` — 35 canonical answer table contracts (32 built by `answers/tables/` + 3 meta-contracts `checked_answers`, `numbers_by_state`, `values_by_place`), 159 logical sources, and 127 SQL/JSON build steps.
- `answers.py:recipe`, `answers.py:given_reasons`, `answers.py:unused_reasons`, & `answers/checked_answers.csv` — deterministic build graph and 159 quality-rule exemptions (660 exploded tuples).
- `answers/assets/doubtful_numbers.csv`, `answers/assets/corrections.csv`, `answers/assets/upstream_errata.csv`, `answers/assets/table_corrections.csv`, `answers/assets/state_files.csv`, `answers/assets/check_tests.csv`, & `answers/assets/maine_places.csv` — public Ring-0 audit trails, build-time overrides, and verification ledgers.
- `site/src/data/table_corrections.csv`, `site/src/data/feeds.json`, `site/src/server/table-corrections.ts:correctTable`, `site/src/server/held-back.ts:heldBackForOffice`, `site/src/server/data-service.ts:readOffices`, `site/src/normalize.ts:resolveFeedUrl`, & `site/src/inconsistent.ts:UNUSUAL` — site overlay patches, 34 wait-time feed configs, holdback matchers, and required uncertainty label.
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

1. **Wave 1 (`wave1/`, commit `e69e15d`, `packId=sha256:ecd462dc90c8aa872b1fb14a427cd2c5c7cf4594172e975153fc76d90b556224`):** 10 node tables (18,032 nodes), 15 predicates (97,631 directed / 75,396 current undirected edges) over EAVS errata/corrections/doubtful/survey/county-district assets; Steps 1–5 (`k*=5`, `spent_gamma=2/5`, `rem_gamma=3/5`, all 5 lenses rejected after retroactive donation upgrade).
2. **Wave 2 (`wave2/`, commit `bbbd69b`, `packId=sha256:6088b74a1dc927c3cfa5eccdca91b7146aca668c3724499325c741cbc1f0a881`):** 10 node tables (8,391 nodes), 25 predicates (17,150 directed / 16,794 current undirected edges) over `sources/*.{json,sql}`, `shared/*.json`, `answers/sources.json`, `answers/tables/*`, `answers/contracts/*`, `site/src/data/{table_corrections.csv,feeds.json,county_districts.csv}`, `answers/assets/{table_corrections,state_files,check_tests}.csv`, `answers/checked_answers.csv`, and `catalog.json`. Replayed Wave 1 bit-for-bit and ran 4 pre-registered lenses (Steps 6–9: `w2_lens1_table_corrections_crosswalk` `e=22.00`, `w2_lens2_source_to_answer_lineage` `e=54.82`, `w2_lens3_wait_time_feeds_config` `e=31.40`, `w2_lens4_quality_evidence_coverage` `e=28.69`, all immediately `REJECTED` at `B_t=65,55,48,43 <= 127`).
3. **Cumulative FDR state (`wave2/fdr_receipt.json`):** `mode=donation_online_ebh`, `delta=1/10`, `horizon_T=10`, `max_bc_replicas=127`, `total_steps=9`, `k*=9`, `spent_gamma_mass=18/25`, `remaining_gamma_mass=7/25` (1 prefix step + full `1/5` geometric tail left for Wave 3; lossless `ebh_session_state` and `elond_session_state` persisted via `to_dict()` for direct `InteractiveRadarSession.from_dict()` resume).

### Five Exploration Lenses

| Lens | Primary `fast-search` / `fast_search` Tools | `dad_data` Target & Output |
| --- | --- | --- |
| 1. Contradiction cycles & overlaps | `explore cut`, `graph four-cycle`, `localize_hodge_cyclic_knots` | Overlapping `doubtful_numbers.csv` / `corrections.csv` cells, `table_corrections.csv` crosswalk drift, `FIPSCode='NA'` collisions |
| 2. Voting & turnout irregularities | `graph radar`, `detect_temporal_bursts`, `explore ablate` | Turnout/baseline swings (`sources/midterm_votes.csv`) checked against `doubtful_numbers.csv` |
| 3. Data quality & non-reporting | `explore macro`, `rank_disguised_dense_cores`, `scan_directory_churn` | Clustered errata/non-reporting cohorts, `checked_answers.csv` Cartesian blind spots, 2024 `mail_rej_oth*` burst |
| 4. Relationships & missing links | `plane_g.scout_missing_links`, `explore bridge`, `graph cte`, `graph sparql` | Source-to-answer schema loss (`sources/law_in_force_events.json`, `sources/purcell_litigation_cases.json`), PLACE crosswalk gaps |
| 5. Candidate insights & witnesses | `InsightCard`, `export_audit_queries`, DuckDB/Python witnesses | Standalone witness + FDR receipt filed via `tk` (`graph-insights`) to owning pods |

## Invariants & Gotchas

- **Never accuse fraud or overclaim:** Every unverified anomaly stays `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) paired with a reproducible witness query until primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`.
- **Peek-proof FDR control:** Pre-register lenses and continue iterative exploration from `$HOME/.cache/dad-data-graph-explorer/wave2/fdr_receipt.json` (`InteractiveRadarSession.from_dict(receipt["ebh_session_state"])`) so wave-to-wave `SupFDR <= 0.10` holds without peeking or retrying `B_t`.
- **Fail-closed PII & `k >= 11` isolation:** Build graph packs ONLY over public Ring-0 / aggregate tables. Never ingest Ring-1 voter PII (`read.py:PRIVATE`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`) or sub-`k=11` cells (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K`).
- **Preserve missingness semantics:** Never coerce `-88`/`-99`/`-77`/`-66` sentinels to `0` when building pack inputs; collapsed sentinels fabricate dense "zero-activity" communities and spurious radar spikes.
- **Verify outliers against tests before filing (Wave 2 negative controls):** `la_county_ca` emitting numeric `wait_minutes=61` alongside `coded_interval_right_censored` is tested intentionally in `tools/wait_time_poller/test/poller.test.ts`; the 3 Tenex feeds on `default_election_date="2024-11-05"` (`tenex_imperialca`, `tenex_sanbenitoca`, `tenex_franklinoh`) reflect last verified HTTP 200 cycles and are overridden at poll time by D1 `election_calendar`; `answers/tables/state_audit_budgets.sql` already excludes Kitsap (`53035`) and Klickitat (`53039`, `Year >= 2023`) as `wa_election_fund_left_out`.
- **Verified `fast-search` packing & Python API gotchas (Waves 1–2):**
  - `ddk-pack graph` requires **half-open** bitemporal intervals `[start_year, end_year)` (`end_year > start_year`) and writes `graph_manifest.json`, whereas `graph pack-atlas` and `pack-parquet` expect `graph_meta.json` alongside `graph.bin` (copy inside cache dir only).
  - `pack-parquet` requires `source_id` (`^[a-z][a-z0-9_-]{0,63}$`) + `member_key` per JSONL doc, and fails closed if a prior `archive-seal.json` exists at the same `release_seq` (remove stale ephemeral cache seal before re-packing).
  - `ServerArchiveReader.external_ids` prepends `<source_id>:` to `member_key` (strip prefix before matching node types), and `graph_density.rank_disguised_dense_cores` returns **global** node IDs in `core["nodes"]` (tuple `(decomp, feats, cores)`).
  - `SessionStepResult` exposes `rejected_now` (not `currently_rejected`), and `plane_g.scout_missing_links(plane_g, graph, lens_nodes, k=N)` returns candidates with `.u`/`.v` node IDs.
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
| Wave 1–2 input scope | Public repo-tracked CSV/JSON/SQL contracts & metadata when `out/` is absent | Blocking exploration on unbuilt `out/` Parquet — delays high-signal structural/crosswalk audits | `answers/assets/` · `sources/` · `site/src/data/` |
| Statistical discipline | Continuous wave-to-wave `InteractiveRadarSession` (`to_dict()` / `from_dict()`) + `"Unusual, not proven wrong"` | Resetting FDR budget per wave or fraud wording — invalidates `SupFDR` control and violates 3-Rule Mandate | `site/src/inconsistent.ts:UNUSUAL` · [DATA_GUIDELINES.md](../DATA_GUIDELINES.md) §4 |
| Privacy & ownership | Public Ring-0 (`k >= 11`) read-only exploration filing `graph-insights` `tk` tickets | Ring-1 voter ingestion or direct cross-pod edits — risks re-identification and breaks disjoint pod ownership | `read.py:PRIVATE` · [SWARM_MISSION.md](SWARM_MISSION.md) §2 |

## Refactor Backlog

- **Wave 2 filed `graph-insights` tickets (routed to owning pods):**
  - `segewfdd-wgy4` (`expert-answers`, linked `sej3dd-itpt`): Reconcile `site/src/data/table_corrections.csv` vs. `answers/assets/table_corrections.csv` crosswalk drift (missing KY `drop_boxes` `local_option -> required` override in `answers`, 6 reverse `law_in_force_elections` fixes + ND/MS `days` absent from `site`, WA Klickitat `53039` vs. Kitsap `53035` `mart-6` parity).
  - `segewfdd-f90l` (`expert-ingestion`, linked `seeufdd-dz38`): Restore 18 site-required & `table_corrections.csv` columns omitted by `sources/law_in_force_events.json` (`value`, `days`, +6 site cols; 27 site corrections) and `sources/purcell_litigation_cases.{json,sql}` (`case_uid`, `status`, `Year`, `court_name`, `is_voting_rights_case`, +5 site cols; 141 site corrections) before native DDK cutover.
  - `segewfdd-yw43` (`expert-answers`): Tighten `answers.py:unused_reasons` from marginal per-column diffs to exact joint `(line, rule, table, years, state_abbr, item)` tuples and split/prune 20 invalid Cartesian `(table, column)` pairs (`answers/checked_answers.csv` L93, L121, L129, L142–L144) plus cross-state L32 / cross-table L28–L30 pairs.
- **Wave 1 filed `graph-insights` tickets (tracking):**
  - `sege0dd-0b4r` (`expert-answers`, `in_progress`): `answers/tables/known_errors.sql` empty-`places` statewide escalation & 53 PLACE-coded IL/MO city-board drops.
  - `sege0dd-vnc0` (`expert-site`, `open`): Literal `'NA'` `FIPSCode` collision in `site/src/server/held-back.ts:heldBackForOffice` & `site/src/server/data-service.ts:readOffices`.
  - `sege0dd-il74` (`expert-quality-publish`, `open`, linked `dd-t9al`): 5 `doubtful_numbers.csv` overlaps with `corrections.csv` + 2 unmasked provisional contradictions.
  - `sege0dd-2vca` (`expert-quality-publish`, `open`): `sources/midterm_votes.csv` unopposed 2014 AL U.S. Senate baseline & 3 missing county-years.
- **Wave 3 expansion (once `out/` Parquet tables are built):** Resume `InteractiveRadarSession.from_dict()` from `wave2/fdr_receipt.json` (`remaining_gamma_mass=7/25`) over built Ring-0 `answers/` Parquet marts and audit the 2024 `mail_rej_oth1..4` 27x temporal burst.
