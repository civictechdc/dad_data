# Graph Explorer Specialist Brief (`docs/context/graph-explorer.md`)

- **Owned paths:** `docs/context/graph-explorer.md` (read-only over public/Ring-0 `dad_data` data and code; routes edits via `tk` tickets tagged `graph-insights`)
- **Last verified commit:** `e69e15d` (2026-12-28)
- **Expert pod:** `expert-graph-explorer`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md)

## Mental Model

`expert-graph-explorer` builds ephemeral, non-PII `csr-v2` graph packs and sealed public `ServerArchive` bundles from Ring-0 `dad_data` assets into `$HOME/.cache/dad-data-graph-explorer/` using `fast-search` (`$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`, pure CPU NumPy/stdlib, zero MLX/GPU).
When local `out/` Parquet tables are absent, Wave 1 packs public repo-tracked assets (`answers/assets/`, `sources/survey_*.csv`, `answers/sources.json`, `answers/contracts/`, `answers/tables/*.sql`, `site/src/data/county_districts.csv`, `site/src/data/feeds.json`).
It scans five pre-registered lenses — contradiction cycles, turnout/registration irregularities, quality/non-reporting clusters, schema/lineage missing links, and county/feed bridges — under peek-proof online FDR control (`InteractiveRadarSession`).
Every unverified anomaly stays labeled `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) until verified against primary filings (`basis=contradiction` vs. `basis=judgment`).
Verified leads ship as `open` `tk` tickets tagged `graph-insights` with a standalone SQL/DuckDB/Python witness query plus the `InteractiveRadarSession` FDR receipt routed to `expert-answers`, `expert-site`, or `expert-quality-publish`.
No binary graph packs enter git, no Ring-1 voter PII or sub-`k=11` cells enter any pack, and no code or data files outside this brief are edited directly by this specialist.

## Architecture & Key Anchors

### `dad_data` Read Surfaces & Handoff Anchors

- `answers/contracts/` & `answers/sources.json` — 35 canonical answer table schemas, join keys, and source column inventories fed into public graph packing.
- `answers.py:recipe` & `answers/tables/known_errors.sql` — deterministic build graph and upstream-errata scope/geography mapping into `state_errors.sql` / `county_errors.sql`.
- `answers/assets/doubtful_numbers.csv`, `answers/assets/corrections.csv`, `answers/assets/upstream_errata.csv`, & `answers/assets/maine_places.csv` — public Ring-0 audit trails, errata overrides, unusual-value notes, and town-to-county crosswalks.
- `sources/survey_traded_rows.sql`, `sources/survey_lists.csv`, `sources/survey_limits.csv`, & `sources/midterm_votes.csv` — multi-tier row-swap SQL, question accounting hierarchies, and midterm ballot-check baselines.
- `site/src/server/findings.ts`, `site/src/server/held-back.ts:heldBackForOffice`, `site/src/server/data-service.ts:readOffices`, & `site/src/inconsistent.ts:UNUSUAL` — downstream finding builder, site holdback matcher, and required uncertainty label.
- `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`, `read.py:PRIVATE`, & `tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` — fail-closed Ring-0/non-PII and `k >= 11` gates defining admissible graph inputs.

### Verified `fast-search` CLI Flags & Python APIs (Pure CPU, `$HOME/Work/fast-silicon/.venv/bin/fast-search`)

- **Pack `csr-v2` + `FSGX0001` + `FSMA0001`:** `fast-search ddk-pack graph --spec <spec.json> --nodes <nodes.jsonl> --edges <edges.jsonl> --out <graph_dir> --emit-fsgx --audience-scope public --auto-build-macro-atlas` (also supports `--prune-two-core`, `--node-key-hash-shard-count`, `--macro-atlas-path`).
- **Pack `FSGA0001` SurpriseAtlas:** `fast-search graph pack-atlas <graph_dir>/graph.bin <out.fsga> --include-triples --node-id-space canonical_doc --json` (also supports `--live-bitset`, `--num-landmarks`).
- **Seal public `ServerArchive` / attach graph:** `fast-search pack-parquet <manifest.json> --out <archive_dir> --graph-path <graph_dir>/graph.bin --surprise-atlas-path <out.fsga> --macro-atlas-path <graph_dir>/macro_atlas.fsma --graph-ext-meta-path <graph_dir>/graph_ext_meta.fsgx --lexical-mode fsbm2 --exact-mode fsek2` (or `fast-search attach-graph <archive_dir> --graph-path ... --surprise-atlas-path ... --macro-atlas-path ... --graph-ext-meta-path ...`).
- **Explore & radar CLI:** `fast-search explore <archive_dir> macro [--top-k N] [--sort-by surprise|curl|curl_per_edge|conflict|bridge|temporal_burst|k_core|density|size] [--json]`; `fast-search graph radar <archive_dir> [--seed-ids CSV] [--top-k N] [--as-of Y] [--probes P] [--json]`; `fast-search explore <archive_dir> cut --nodes ... [--flow-mode f_all|f_conflict|unit_directed] [--method auto|exact_cholesky|jl_pcg] [--json]`; `fast-search explore <archive_dir> bridge --broker <id> [--nodes ...] [--json]`; `fast-search explore <archive_dir> ablate --nodes ... [--targets ...] [--top-k N] [--json]`.
- **Structural queries:** `fast-search graph four-cycle <archive_dir> --predicates P1 P2 [P3 P4] [--directions fwd|inv|undir x4] [--pattern-kind butterfly|bipartite|directed] [--limit N] [--canonical-dedup] [--json]`; `fast-search graph sparql <archive_dir> --triples JSON [--soft]`; `fast-search graph cte <archive_dir> --source S --target T`.
- **Verified Python APIs (`$HOME/Work/fast-silicon/.venv/bin/python`):** `fast_search.server_archive.ServerArchiveReader.open`; `fast_search.plane_g.{PlaneGIndex.build, scout_missing_links}`; `fast_search.graph_density.{extract_simple_current_undirected, scan_directory_churn, detect_temporal_bursts, rank_disguised_dense_cores, solve_hodge_jacobi_pcg, localize_hodge_cyclic_knots}`; `fast_search.graph_session.{InteractiveRadarSession, DonationOnlineEBHState, DonationELONDState}`; `fast_search.surprise_radar.{SurpriseRadar, export_audit_queries}`.

### Wave 1 Public/Ring-0 Pack Recipe (Out-of-Repo Cache Only)

Store all inputs, packs, and receipts strictly under `$HOME/.cache/dad-data-graph-explorer/wave1/` (never inside git):

1. **Extract Ring-0 nodes (10 node tables, 18,032 nodes) & bitemporal edges (15 predicates, 97,631 directed / 75,396 current undirected edges)** from public repo files: `upstream_errata.csv`, `corrections.csv`, `doubtful_numbers.csv` (`asserted=False`), `maine_places.csv`, `table_corrections.csv`, `sources/survey_{lists,limits,answers}.csv`, `answers/sources.json`, `answers/contracts/*.json`, `answers/tables/*.sql`, `site/src/data/{county_districts.csv,feeds.json,table_corrections.csv}`. Assert zero `-66/-77/-88/-99` sentinel coercion and zero Ring-1/sub-`k=11` inputs.
2. **Pack & seal:** run `fast-search ddk-pack graph ... --emit-fsgx --audience-scope public --auto-build-macro-atlas`, copy `graph_manifest.json` → `graph_meta.json` inside `$HOME/.cache/dad-data-graph-explorer/wave1/graph_bundle/` (required by `pack-atlas` and `pack-parquet`), run `fast-search graph pack-atlas` (`FSGA0001`), and seal via `fast-search pack-parquet` (JSONL docs carrying `id`, `source_id`, `member_key`, `title`, `text`).
3. **Run 5 pre-registered lenses through `InteractiveRadarSession`** (`mode="donation_online_ebh"`, `delta=1/10`, `horizon_T=10`, `max_bc_replicas=127`) plus `explore macro`, `explore cut/bridge/ablate`, `graph four-cycle`, `graph_density.*`, and `plane_g.scout_missing_links`; persist the FDR receipt at `$HOME/.cache/dad-data-graph-explorer/wave1/fdr_receipt.json` (Wave 1 receipt: `k*=5`, `spent_gamma=2/5`, `rem_gamma=3/5`, all 5 lenses rejected after retroactive donation upgrade).

### Five Exploration Lenses

| Lens | Primary `fast-search` / `fast_search` Tools | `dad_data` Target & Output |
| --- | --- | --- |
| 1. Contradiction cycles & overlaps | `explore cut`, `graph four-cycle`, `localize_hodge_cyclic_knots` | Overlapping `doubtful_numbers.csv` / `corrections.csv` cells, `FIPSCode='NA'` collisions, swapped rows |
| 2. Voting & turnout irregularities | `graph radar`, `detect_temporal_bursts`, `explore ablate` | Turnout/baseline swings (`sources/midterm_votes.csv`) checked against `doubtful_numbers.csv` |
| 3. Data quality & non-reporting | `explore macro`, `rank_disguised_dense_cores`, `scan_directory_churn` | Clustered errata/non-reporting cohorts (`known_errors.sql`, 2024 `mail_rej_oth*` burst) |
| 4. Relationships & missing links | `plane_g.scout_missing_links`, `explore bridge`, `graph cte`, `graph sparql` | Unlinked jurisdiction/table/errata relations and PLACE-coded city-board crosswalk gaps |
| 5. Candidate insights & witnesses | `InsightCard`, `export_audit_queries`, DuckDB/Python witnesses | Standalone witness + FDR receipt filed via `tk` (`graph-insights`) to owning pods |

## Invariants & Gotchas

- **Never accuse fraud or overclaim:** Every unverified anomaly stays `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) paired with a reproducible witness query until primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`.
- **Peek-proof FDR control:** Pre-register lenses and run iterative exploration through `fast_search.graph_session.InteractiveRadarSession` (`donation_online_ebh` / `donation_elond`); persist receipts in `$HOME/.cache/dad-data-graph-explorer/` so wave-to-wave error control holds.
- **Fail-closed PII & `k >= 11` isolation:** Build graph packs ONLY over public Ring-0 / aggregate tables. Never ingest Ring-1 voter PII (`read.py:PRIVATE`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`) or sub-`k=11` cells (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K`).
- **Preserve missingness semantics:** Never coerce `-88`/`-99`/`-77`/`-66` sentinels to `0` when building pack inputs; collapsed sentinels fabricate dense "zero-activity" communities and spurious radar spikes.
- **Verified `fast-search` packing gotchas (Wave 1):**
  - `ddk-pack graph` requires **half-open** bitemporal intervals `[start_year, end_year)` (`end_year > start_year`; single cycle `y` must use `[y, y+1)`).
  - `ddk-pack graph` writes `graph_manifest.json`, whereas `graph pack-atlas` and `pack-parquet --graph-path <dir>/graph.bin` expect `graph_meta.json` alongside `graph.bin` (copy inside the out-of-repo cache dir only).
  - `pack-parquet` JSONL inputs require `source_id` (`^[a-z][a-z0-9_-]{0,63}$`) and `member_key` per row to seal a `ServerArchive` (`archive-seal.json`).
  - `graph_density.rank_disguised_dense_cores` returns **global** node IDs in `core["nodes"]` (index directly into `external_ids`, not `g.live_ids`).
  - Open sealed archives in Python via `fast_search.server_archive.ServerArchiveReader.open(archive_dir)` (not `ServerArchive`).
- **Out-of-repo cache & zero leaks:** Store all packs/receipts in `$HOME/.cache/dad-data-graph-explorer/`; never commit binaries, `.tickets/`, or literal home paths/tilde shortcuts.

## DI Seams & Test Surface

- **External CLI boundary:** Invoke `$HOME/Work/fast-silicon/.venv/bin/fast-search` (or `PATH`) with cache `$HOME/.cache/dad-data-graph-explorer/`; do not add `fast-search` or NumPy to `dad_data`'s `pyproject.toml`.
- **Witness-first handoff:** Every `graph-insights` `tk` ticket carries a standalone DuckDB/SQL/Python witness query runnable directly on `dad_data` (zero graph-pack dependency) plus the `InteractiveRadarSession` FDR receipt.
- **Verification commands:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene`

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Package placement | External CLI/library (`$HOME/Work/fast-silicon/.venv/bin/fast-search`) | Vendoring `fast-search` into `dad_data` `pyproject.toml` — bloats CI dependencies and blurs repo boundaries | `pyproject.toml` |
| Artifact storage | Out-of-repo cache in `$HOME/.cache/dad-data-graph-explorer/` | Committing `csr-v2` / `FSGA0001` / `FSMA0001` packs — pollutes git history with regenerable binaries | [DOC_STANDARD.md](../DOC_STANDARD.md) §2 |
| Wave 1 input scope | Public repo-tracked CSV/JSON/SQL assets when `out/` is absent | Blocking exploration on unbuilt `out/` Parquet — delays high-signal structural audits of live errata/lineage | `answers/assets/` · `sources/` |
| Statistical discipline | Peek-proof online FDR via `InteractiveRadarSession` + `"Unusual, not proven wrong"` label | Unadjusted p-value scanning or fraud wording — inflates false positives and violates 3-Rule Integrity Mandate | `site/src/inconsistent.ts:UNUSUAL` · [DATA_GUIDELINES.md](../DATA_GUIDELINES.md) §4 |
| Privacy & ownership | Public Ring-0 (`k >= 11`) read-only exploration filing `graph-insights` `tk` tickets | Ring-1 voter ingestion or direct cross-pod edits — risks re-identification and breaks disjoint pod ownership | `read.py:PRIVATE` · [SWARM_MISSION.md](SWARM_MISSION.md) §2 |

## Refactor Backlog

- **Wave 1 filed `graph-insights` tickets (routed to owning pods):**
  - `sege0dd-0b4r` (`expert-answers`): Fix `answers/tables/known_errors.sql` escalating 61 empty-`places` local errata to statewide `state_errors.sql` and dropping 53 PLACE-coded IL/MO city-board errata via `left(fips, 5)`.
  - `sege0dd-vnc0` (`expert-site`): Normalize literal `'NA'` `FIPSCode` as missing in `site/src/server/held-back.ts:heldBackForOffice` and `site/src/server/data-service.ts:readOffices` (18 `corrections.csv` rows, 13 in WI 2008).
  - `sege0dd-il74` (`expert-quality-publish`, linked `dd-t9al`): Prune 5 `doubtful_numbers.csv` cells overlapping `corrections.csv`, add disjointness test in `tests/test_corrections.py`, and audit 2 unmasked provisional contradictions (`CA_2022_SAN_BERNARDINO_PROVISIONAL_INCOMPLETE`, `TX_2022_BELL_PROVISIONAL_ZERO_ARTIFACT`).
  - `sege0dd-2vca` (`expert-quality-publish`): Fix `sources/midterm_votes.csv` unopposed 2014 AL U.S. Senate baseline (`818,090` votes) and 3 missing county-years (`TX 2010 48207`, `TX 2022 48165`, `WY 2006 56029`).
- **Wave 2 expansion (once `out/` Parquet tables are built):** Pack full Ring-0 `answers/` Parquet mart tables alongside repo metadata, continuing the persisted Wave 1 `InteractiveRadarSession` FDR budget (`remaining_gamma_mass=3/5`) in `$HOME/.cache/dad-data-graph-explorer/` and auditing the 2024 `mail_rej_oth1..4` 27x temporal burst.
