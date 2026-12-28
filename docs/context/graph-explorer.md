# Graph Explorer Specialist Brief (`docs/context/graph-explorer.md`)

- **Owned paths:** `docs/context/graph-explorer.md` (read-only over public/Ring-0 `dad_data` data and code; routes edits via `tk` tickets tagged `graph-insights`)
- **Last verified commit:** `1c8149b` (2026-12-27)
- **Expert pod:** `expert-graph-explorer`
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [answers.md](answers.md) · [quality-publish.md](quality-publish.md) · [site.md](site.md) · [tools.md](tools.md)

## Mental Model

`expert-graph-explorer` builds ephemeral, non-PII `csr-v2` graph packs from public `dad_data` Parquet/DDK outputs into `$HOME/.cache/dad-data-graph-explorer/` using `fast-search` (`$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`, pure CPU NumPy/stdlib, zero MLX/GPU).
It scans the graph through five lenses — contradiction cycles, turnout/voting irregularities, correlated non-reporting and sentinel defects, unlinked relationships, and candidate insights — while spending a peek-proof online FDR budget in `InteractiveRadarSession`.
Every anomaly stays labeled `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) until verified against primary filings (`basis=contradiction` vs. `basis=judgment`).
Verified leads ship as `tk` tickets tagged `graph-insights` with a reproducible SQL/Parquet witness query (via `export_audit_queries`) routed to the owning domain pod (`expert-answers`, `expert-site`, or `expert-quality-publish`).
No binary graph packs enter git, no Ring-1 voter-level PII or sub-`k=11` cells enter any graph pack, and no code or data files outside this brief are edited directly by this specialist.

## Architecture & Key Anchors

### `dad_data` Read Surfaces & Handoff Anchors

- `answers/contracts/` — 35 canonical answer table schemas and join keys fed into public graph packing.
- `answers.py:recipe` — deterministic build graph definition; reference for table lineage and reproducible SQL witnesses.
- `answers/assets/doubtful_numbers.csv` & `answers/assets/corrections.csv` — existing unusual-value notes and `basis=contradiction` / `basis=judgment` overrides to deduplicate against before filing new tickets.
- `sources/survey_traded_rows.sql` — multi-tier row-matching SQL seam where cycle and 4-cycle checks inspect swapped or duplicated filings.
- `site/src/server/findings.ts` & `site/src/inconsistent.ts:UNUSUAL` — downstream finding builder and required uncertainty label for public `site/` insights.
- `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py` (`PRIVATE_RESTRICTED_LICENSE`), `read.py:PRIVATE`, & `tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` — fail-closed Ring-0/non-PII and `k >= 11` gates defining admissible graph inputs.

### External `fast-search` / `fast-graph` CLI & Python APIs (Pure CPU, `$HOME/Work/fast-silicon/.venv/bin/fast-search` or `PATH`)

- **Pack & attach:** `fast-search ddk-pack graph` packs a DDK `csr-v2` graph (+ optional `FSGX0001`/`FSMA0001` Macro-Atlas) from `dad_data` Parquet/DDK outputs; `fast-search attach-graph` atomically attaches/upgrades a `csr-v2` graph (+ `FSGA0001`/`FSMA0001`/`FSGX0001` sidecars) on a sealed `ServerArchive`; `fast-search graph pack-atlas` packs an `FSGA0001` `SurpriseAtlas` from a `csr-v2` graph.
- **Radar & macro/local exploration:** `fast-search graph radar` (`BesagCliffordEBHCalibrator`, `HubCappedTwoHopCalibrator`, `InsightCard`, `export_audit_queries`); `fast-search explore macro` / `fast-search graph macro` (Leiden communities, Batagelj-Zaversnik k-core, STPGC `beta_1` quotient, global predicate/churn pills); `fast-search explore cut` (`pinpoint_knot_cut`, `extract_hodge_hierarchy`); `fast-search explore bridge` (`expand_bridge`); `fast-search explore ablate` (`what_if_remove`).
- **Structural queries:** `fast-search graph sparql`, `fast-search graph cte`, and `fast-search graph four-cycle` for exact or soft-`(k-1)` bitemporal SPARQL BGP, shortest directed path, and typed 4-cycle / butterfly queries.
- **Python APIs (`fast_search` package):** `fast_search.plane_g.scout_missing_links` (zero-embedding Variance-Stabilized Configuration-Model Plane G missing-link scout); `fast_search.graph_density.{scan_directory_churn, detect_temporal_bursts, rank_disguised_dense_cores, localize_hodge_cyclic_knots}`; `fast_search.graph_session.InteractiveRadarSession` (`DonationOnlineEBHState`, `DonationELONDState`).

### Five Exploration Lenses

| Lens | Primary `fast-search` / `fast_search` Tools | `dad_data` Target & Output |
| --- | --- | --- |
| 1. Data irregularities & contradiction cycles | `explore cut`, `graph four-cycle`, `localize_hodge_cyclic_knots` | Swapped rows, cyclic alias/crosswalk inconsistencies (`sources/survey_traded_rows.sql`, `answers/assets/corrections.csv`) |
| 2. Voting & turnout irregularities | `graph radar`, `detect_temporal_bursts`, `explore ablate` (`what_if_remove`) | Surprising cross-cycle or peer-jurisdiction shifts checked against `answers/assets/doubtful_numbers.csv` before filing |
| 3. Data quality & correlated non-reporting | `explore macro`, `rank_disguised_dense_cores`, `scan_directory_churn` | Clustered `-88`/`-99` sentinel gaps, denominator mismatches, and stale/churning release cohorts |
| 4. New relationships & missing links | `plane_g.scout_missing_links`, `explore bridge`, `graph cte`, `graph sparql` | Unlinked jurisdiction/policy/budget relations, bridge brokers, and bitemporal path drift across `answers/contracts/` |
| 5. Candidate insights for `site/` & researchers | `InsightCard`, `export_audit_queries` | Reproducible SQL/Parquet witness query handed off via `tk` (`graph-insights`) to `expert-answers`, `expert-site`, or `expert-quality-publish` |

## Invariants & Gotchas

- **Never accuse fraud or overclaim:** Every graph or statistical finding starts strictly as `"Unusual, not proven wrong"` (`site/src/inconsistent.ts:UNUSUAL`) paired with a reproducible witness query. Promote to an error claim only after primary-filing verification establishes `basis=contradiction` vs. `basis=judgment`.
- **Peek-proof FDR control:** Route iterative exploration through `fast_search.graph_session.InteractiveRadarSession` (`DonationOnlineEBHState`, `DonationELONDState`) so adaptive stopping and repeated slicing over noisy election cells cannot p-hack discoveries.
- **Fail-closed PII & `k >= 11` isolation:** Build graph packs ONLY over public, aggregate, or Ring-0 non-PII tables (`answers/`, public `sources/`, Ring-0 Silver aggregates). Never ingest Ring-1 voter-level PII (`read.py:PRIVATE`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`) or sub-`k=11` cells (`tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K`).
- **Out-of-repo cache only:** Store `csr-v2`, `FSGA0001`, `FSMA0001`, and `FSGX0001` packs strictly in `$HOME/.cache/dad-data-graph-explorer/`. Never commit binary graph packs, sidecars, or derived dumps into `dad_data`.
- **Check existing audit trails first:** Cross-check `answers/assets/doubtful_numbers.csv` and `answers/assets/corrections.csv` before filing `graph-insights` tickets so known filed anomalies are not re-reported as fresh discoveries.
- **Preserve missingness semantics:** Never replace `-88`/`-99`/`-77`/`-66` sentinels with `0` when building pack inputs; collapsed sentinels fabricate dense "zero-activity" communities and spurious `graph radar` spikes.
- **Pure CPU & zero external writes:** Run `fast-search` strictly on CPU (NumPy/stdlib, zero MLX/GPU assumptions) and never edit code/data outside `docs/context/graph-explorer.md` — hand off fixes via `tk` tickets tagged `graph-insights`.

## DI Seams & Test Surface

- **External CLI boundary:** Keep `fast-search` invocations behind `$HOME/Work/fast-silicon/.venv/bin/fast-search` (or `PATH`) with cache path `$HOME/.cache/dad-data-graph-explorer/`; do not add `fast-search` or NumPy to `dad_data`'s `pyproject.toml`.
- **Witness-first verification:** Every `graph-insights` ticket must carry a standalone SQL/Parquet witness query (from `export_audit_queries` or equivalent DuckDB query over `answers/`) plus the `InteractiveRadarSession` FDR receipt so owning pods can reproduce findings without loading graph packs.
- **Existing `dad_data` hygiene gates:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene`
- **No invented flags:** Run `--help` on the installed `fast-search` subcommand before scripting pack or query flags for a wave run.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Package placement | External CLI/library (`$HOME/Work/fast-silicon/.venv/bin/fast-search`) | Vendoring `fast-search` into `dad_data` `pyproject.toml` — bloats CI dependencies and blurs repo boundaries | `pyproject.toml` |
| Artifact storage | Out-of-repo cache in `$HOME/.cache/dad-data-graph-explorer/` | Committing `csr-v2` / `FSGA0001` / `FSMA0001` packs — pollutes git history with large regenerable binaries | [DOC_STANDARD.md](../DOC_STANDARD.md) §2 |
| Statistical discipline | Peek-proof online FDR via `InteractiveRadarSession` + `"Unusual, not proven wrong"` label | Unadjusted p-value scanning or fraud wording — produces false positives and violates 3-Rule Integrity Mandate | `site/src/inconsistent.ts:UNUSUAL` · [DATA_GUIDELINES.md](../DATA_GUIDELINES.md) §4 |
| Privacy boundary | Public / aggregate / Ring-0 non-PII tables (`k >= 11`) only | Including Ring-1 voter rows or unsuppressed cells — risks re-identification via graph neighborhoods or 2-hop bridges | `read.py:PRIVATE` · `tools/voter_panel_partner_kit/export_partner_churn.py:DEFAULT_MIN_CELL_K` |
| Ownership & edits | Read-only specialist filing `graph-insights` `tk` tickets | Direct cross-pod edits to `answers/`, `site/`, or `sources/` — violates disjoint ownership and bypasses pod invariants | [SWARM_MISSION.md](SWARM_MISSION.md) §2 |

## Refactor Backlog

- **Initial public-only pack recipe:** After the first wave run, record verified `fast-search ddk-pack graph` invocation notes (without binary artifacts) for the Ring-0 `answers/` Parquet outputs.
- **Deduplication baseline:** Cross-index `answers/assets/doubtful_numbers.csv` and `answers/assets/corrections.csv` keys against `export_audit_queries` outputs so recurring known anomalies are suppressed cleanly during wave triage.
- **FDR budget continuity:** Track wave-to-wave `InteractiveRadarSession` state outside git in `$HOME/.cache/dad-data-graph-explorer/` so multi-wave re-scans preserve peek-proof error control.
