# Cross-Table & Multi-Warehouse Harvester Context Brief

- **Owner:** `expert-harvester` (read-only across `dad_data` tables & sibling federated warehouses; routes fixes/joins via `tk` tickets)
- **Last verified commit:** `85783bc` (2026-12-28)
- **Scope:** Cross-table joins inside `dad_data` (`94` published `eavs-clc` tables, `35` `answers/tables/` SQL marts, `catalog.json`, `wording.json`) and cross-warehouse discovery across the 6-catalog public federation (`eavs-clc`, `refspec` [40 live tables], `spicyentities-v2`, `spicygov`, `congressional-tech`, `spicyregs`) PLUS upstream raw-supply & parsing repo **`spicy-docs`** (`$HOME/Work/spicy-stack/spicy-docs`: `100` source modules, `spicy_docs_citations`, `spicy_docs_persons`) using pure-CPU DuckDB and `fast-search` / `fast-graph`.

## Mental Model

`dad_data` does not live alone: its `94` tables participate in a 6-catalog public-data federation (`544` graph nodes, `942` edges, `132` ontology concepts) supplied by `spicy-docs` (`100` federal/state source modules + zero-dep `spicy_docs_citations` & `spicy_docs_persons`) alongside RefSpec, `spicyentities-v2`, SpicyGov, Congressional Tech, and SpicyRegs.
Today `92.5%` (`86/93`) of `eavs-clc` tables have zero cross-catalog edges, `80/544` tables sit in `26` disconnected islands, `RefSpec` is leveraged at `< 15%`, `10` complete `spicy-docs` accountability sources still have `0` nodes in `record-graph.json`, and `dad_data`/`spicydash`/`spicyentities-v2` have `0` imports of `spicy_docs_citations` or `spicy_docs_persons`.
`expert-harvester` continuously mines cross-table, cross-warehouse, and `spicy-docs` dark-supply/citation/person-resolution opportunities, schema/grain contradictions, orphaned tables, and defensible compound insights—filing deduplicated, falsification-gated `tk` tickets for owning pods without editing domain code.

## Architecture & Key Anchors

- **Primary `dad_data` catalog & answer surfaces:** `catalog.json` (release pointer, `linked` declarations, `added`/`retired` tables), `wording.json` (`94` catalog descriptions), `answers.ddk.json`, `answers/sources.json`, `answers/tables/*.sql` (`35` marts), `site/src/server/topics.ts` (`TOPICS`, `TOPIC_COMPANION_TABLES`, `STATE_SCOPED_COMPANIONS`, `COUNTY_SCOPED_COMPANIONS`).
- **Federated warehouse & upstream supply topology (read-only live pointers):**
  - Federation pointer: `https://data.spicygov.ai/ddk-catalogs/federation/current.json` (`federation.json`, `record-graph.json`, `ontology-index.json`).
  - Upstream supply & parsing repo: `$HOME/Work/spicy-stack/spicy-docs` (`src/spicy_docs/sources/` `100` modules incl. `cisa_dotgov`, `openstates_people`, `irs_527`, `nppes`, `cms_ownership`, `hospital_cost_reports`, `omb_apportionments`, `opm_plumbook`, `ofac`, `cbo_eval_projections`, `senate_travel`, `scorecards/` [`118+` adapters], `ferc/`, `cftc_comments/`, `sec_comments/`, `usitc_edis/`, `epa_tri`, `usac_erate`; `src/spicy_docs_citations/` `22.5K`L zero-dep legal citation & `engine_evidence` parser; `persons/src/spicy_docs_persons/` `4.3K`L zero-dep closed-roster person resolver; `extraction/leaf_anchors.py`; `interpretation/`).
  - Sibling warehouses: `$HOME/Work/spicy-stack/RefSpec` (`40` live tables: `agency-registry-*`, `usc-oracle-*`, `usc-section-moves`, `cfr-part-*`, `omb-control-numbers`, `executive-order-changes`, `atlas-*`), `$HOME/Work/spicyentities-v2` (rollover `ss-79jz`), `$HOME/Work/spicydash`, `$HOME/Work/congressional-tech`, `$HOME/Work/spicy-stack/spicy-regs`.
- **Execution & graph-discovery engines (Part 4.1 routing boundary):**
  - Offline `>= 2M`-edge OLAP, denominators, EB shrinkage, and Kaplan-Meier survival: **DuckDB** (`python3` + `.venv`).
  - Calibrated graph discovery, zero-UBC serving, 1–6 hop conduit-blocked BiBFS, and `Hot1024` witness packing: **`fast-search` / `fast-graph`** (`$HOME/Work/fast-silicon/packages/fast-search/GRAPH_INSIGHTS_GUIDE.md`; `csr-v2`, `FSGX0001`, `FSMA0001`, `FSEK0002`, `FSPG0001`, `graph_audit.py`).

## Invariants & Gotchas

- **Read-only on code & live publishes:** Never edit domain code outside `docs/context/warehouse-harvester.md`; never run `publish.py --publish`, `wrangler deploy`, or push external repos. Route all code/schema/UI work via deduplicated `tk` tickets (`contracts`, `graph-insights`, `answers`, `ingestion`, `site`, `publish`).
- **1-Source-of-Truth Purview Split:** `spicy-docs` (+ `citations` + `persons`) owns raw source acquisition & stateless lexical parsing (*printed coordinates*); `RefSpec` owns Ring-1 canonical registries; `spicyentities-v2` owns Ring-2/3 durable entity graphs (`names.py` `name-normalize@2` stays SQL-locked; use `spicy_docs_persons` only for closed public-official rosters, never voter-file PII or open private populations!).
- **Citation Rigor & Privacy Walls:** Admit only `strict`/`balanced` (`truncated=False`) `engine_evidence.py` citations into `ASSERTED` edges (keep `permissive` range-expansions in `HYPOTHESIS_SIGNAL`). Never bypass `k >= 11` 2D complementary suppression, `audienceScope="enclave_private"` (`403` fail-closed), `spicyentities-v2` `public_v0`/`public_v1` + Daniel Anderl barriers, or E1/E2 exact-ID OFAC screening. Never sum `cash_disbursement` with `contract_ceiling_award`, or `epa_tri` `Grams` with `Pounds`.
- **Conduit & Ontology Hygiene:** Block multi-hop transit through `dim-state` (`deg=133`), `dim-county-*` (`deg=57`), registered agents, DAFs, and courts (`FSGX0001` `node_hub_class_u8 >= 1`, `blockConduitTransit: true`); never collapse historical/agency/vendor rebrands via `owl:sameAs` (use dated acyclic `org:ChangeEvent` and directed `skos:exactMatch`).
- **Target `spicyentities-v2` & Anti-Sprawl Folding (`IA-04`):** Anchor all new entity joins on v2 (`ss-79jz`) rather than retiring v1; fold newly surfaced `spicy-docs` datasets into existing dashboards/spokes (0 new standalone dashboards) and pair every harvested insight with a competing explanation + cheapest control.

## DI Seams & Test Surface

- **Context brief gate:** `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py`
- **Ticket dedup & hygiene:** `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py sync && python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene && TICKETS_DIR="$PWD/.tickets" tk dep cycle`
- **Cross-warehouse read-only audit probes:** DuckDB SQL against local/public Parquets + `fast-search graph-audit` / `audit_graph_schema` / `scout_split_entities` (`$HOME/Work/fast-silicon/.venv/bin/fast-search`) + `record-graph.json` WCC/edge-matrix checks + `spicy-docs` `sources/` vs. `record-graph.json` dark-supply diffs.

## Prior Decisions & Tradeoffs

- **Check `spicy-docs` Before External Acquisition:** Always audit `$HOME/Work/spicy-stack/spicy-docs/src/spicy_docs/sources/` before filing new external-acquisition tickets (it already ships `cisa_dotgov`, `openstates_people`, `irs_527`, `nppes`, `cms_ownership`, `omb_apportionments`, `opm_plumbook`, `ofac`, `scorecards/`, `ferc/`, `cftc_comments/`, `sec_comments/`, `usitc_edis/`).
- **Foundational L2 Spines Before One-Off Dashboards:** Prioritize reusable join spines (S1 U.S. Code/CFR/OMB via RefSpec + `spicy_docs_citations`, S2 session-scoped `cd-118/119/120`, S3 `spicyentities-v2` election institutional roster, S4 reconnecting `>= 60/80` stranded oversight tables, S5 shared Stage-0 `FSEK0002` + `spicy_docs_citations`) over isolated UI charts.
- **No Uncorroborated Name+State Auto-Merges:** Never merge business charters or election vendors on `(legal_name, state)` (`97.8%–98.8%` collision rate); require UEI/EIN/GLEIF-LEI corroboration with `>= 99%` blind-audit precision.
- **Three-Engine Split:** Keep `>= 2M`-edge OLAP/shrinkage/survival in DuckDB, local 1-hop relational/FTS5 lookups in SQLite, and zero-UBC calibrated discovery + 1–6 hop edge/browser BiBFS + `FSPG0001` witness packs in `fast-search`.

## Refactor Backlog

- `dd-d4js`: Fix `usps-district-tail-variance-fy21-fy26` 0-edge orphan (`93 -> 94`), unify duplicate SPD-15 URNs (`race-taxonomy-vintage` vs. `race-schema-vintage`), and wire `funder_ein` on `irs-990-election-grants-2021-2025`.
- `dd-ns9e`: Build session-scoped Congressional District Spine S2 (`dim-cd-118/119/120` `when`-guarded bridges, `mart_8` block-VAP Manski bounds with verified-zero VCU guard, and UF VEP denominator basis).
- `dd-qf60`: Acquire Tier-1 external companion datasets (`2026 EAVS crosswalk`, full `2022 ALFIN`, `EAC Voting System Certifications`) and Tier-2 deltas (DOJ CRT, PRC `N2024-1`, USPS `IMb`, HAVA grants, plus `spicy-docs` `cisa-dotgov`/`openstates` deltas).
- `dd-gi9y`: Adopt `spicy_docs_citations` for election statutes/cases and surface already-published `spicygov:cisa-dotgov-domains` and `openstates-people` on `vote.civictechdc.org`.
- Sibling federation & `spicy-docs` spines tracked in `$HOME/Work/spicy-stack/.tickets/` (`dd-5kt6`, `dd-jbz0`, `dd-7oek`, `dd-5c5c`, `dd-269l` blockers, `dd-9c9g` `spicy_docs_citations` + `spicydash` regex retirement, `dd-8el4` 10-source dark-supply publish), `$HOME/Work/congressional-tech/.tickets/dd-kdc4` (`spicy_docs_persons` consolidation), and `$HOME/Work/fast-silicon/.tickets/dd-dvcx`.
