# Cross-Table & Multi-Warehouse Harvester Context Brief

- **Owner:** `expert-harvester` (read-only across `dad_data` tables & sibling federated warehouses; routes fixes/joins via `tk` tickets)
- **Last verified commit:** `6a95dca` (2026-12-28)
- **Scope:** Cross-table joins inside `dad_data` (`94` published `eavs-clc` tables, `35` `answers/tables/` SQL marts, `catalog.json`, `wording.json`) and cross-warehouse discovery across the 6-catalog public federation (`eavs-clc`, `refspec` [40 live tables], `spicyentities-v2`, `spicygov`, `congressional-tech`, `spicyregs`) using pure-CPU DuckDB and `fast-search` / `fast-graph`.

## Mental Model

`dad_data` does not live alone: its `94` tables participate in a 6-catalog public-data federation (`544` graph nodes, `942` edges, `132` ontology concepts) alongside RefSpec, `spicyentities-v2`, SpicyGov, Congressional Tech, and SpicyRegs.
Today `92.5%` (`86/93`) of `eavs-clc` tables have zero cross-catalog edges (`0` direct edges to `refspec`, `congressional-tech`, or `spicyregs`), `80/544` tables sit in `26` disconnected islands, and `RefSpec` is leveraged at `< 15%`.
`expert-harvester` continuously mines cross-table and cross-warehouse join opportunities, schema/grain contradictions, orphaned tables, underused reference spines, and defensible compound insights—filing deduplicated, falsification-gated `tk` tickets for owning pods without editing domain code.

## Architecture & Key Anchors

- **Primary `dad_data` catalog & answer surfaces:** `catalog.json` (release pointer, `linked` declarations, `added`/`retired` tables), `wording.json` (`94` catalog descriptions), `answers.ddk.json`, `answers/sources.json`, `answers/tables/*.sql` (`35` marts), `site/src/server/topics.ts` (`TOPICS`, `TOPIC_COMPANION_TABLES`, `STATE_SCOPED_COMPANIONS`, `COUNTY_SCOPED_COMPANIONS`).
- **Federated warehouse topology (read-only live pointers):**
  - Federation pointer: `https://data.spicygov.ai/ddk-catalogs/federation/current.json` (`federation.json`, `record-graph.json`, `ontology-index.json`).
  - Sibling warehouses: `$HOME/Work/spicy-stack/RefSpec` (`40` live tables: `agency-registry-*`, `usc-oracle-*`, `usc-section-moves`, `cfr-part-*`, `omb-control-numbers`, `executive-order-changes`, `atlas-*`), `$HOME/Work/spicyentities-v2` (rollover `ss-79jz`), `$HOME/Work/spicydash`, `$HOME/Work/congressional-tech`, `$HOME/Work/spicy-stack/spicy-regs`.
- **Execution & graph-discovery engines (Part 4.1 routing boundary):**
  - Offline `>= 2M`-edge OLAP, denominators, EB shrinkage, and Kaplan-Meier survival: **DuckDB** (`python3` + `.venv`).
  - Calibrated graph discovery, zero-UBC serving, 1–6 hop conduit-blocked BiBFS, and `Hot1024` witness packing: **`fast-search` / `fast-graph`** (`$HOME/Work/fast-silicon/packages/fast-search/GRAPH_INSIGHTS_GUIDE.md`; `csr-v2`, `FSGX0001`, `FSMA0001`, `FSEK0002`, `FSPG0001`, `graph_audit.py`).

## Invariants & Gotchas

- **Read-only on code & live publishes:** Never edit domain code outside `docs/context/warehouse-harvester.md`; never run `publish.py --publish`, `wrangler deploy`, or push external repos. Route all code/schema/UI work via deduplicated `tk` tickets (`contracts`, `graph-insights`, `answers`, `ingestion`, `site`, `publish`).
- **3-Rule Data Integrity & Privacy Walls:** Never bypass `k >= 11` 2D complementary suppression, `audienceScope="enclave_private"` (`403` fail-closed), or `spicyentities-v2` `public_v0` (`CC0-1.0`) vs. `public_v1` (`CC-BY-NC-4.0`) + Daniel Anderl barriers. Never sum `cash_disbursement` with `contract_ceiling_award`.
- **Conduit & Ontology Hygiene:** Block multi-hop transit through `dim-state` (`deg=133`), `dim-county-*` (`deg=57`), registered agents, DAFs, and courts (`FSGX0001` `node_hub_class_u8 >= 1`, `blockConduitTransit: true`); never collapse historical/agency/vendor rebrands via `owl:sameAs` (use dated acyclic `org:ChangeEvent` and directed `skos:exactMatch`).
- **Target `spicyentities-v2`, not retiring v1:** Anchor all new entity joins on v2 (`entities`, `scheme`+`identifier_value`, `keyEncoding="at"`, `ss-79jz`) rather than retiring v1 `organization-crosswalk`.
- **Statistical & Editorial Falsification Gates:** Every harvested cross-table insight MUST pair a competing explanation + cheapest control (e.g., non-late signature placebo for USPS RTO, `Exclude Ohio` for ERIC notices, `positive -> -99` for EAVS core drops, aged `>= 36`-month NPRM cohorts for rulemaking) and obey Design Council restraint (no public composite "corruption/friction" scores; plain-English Layer 1 copy; `ASSERTED` / `DERIVED` / `HYPOTHESIS_SIGNAL` firewall).

## DI Seams & Test Surface

- **Context brief gate:** `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py`
- **Ticket dedup & hygiene:** `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py sync && python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene && TICKETS_DIR="$PWD/.tickets" tk dep cycle`
- **Cross-warehouse read-only audit probes:** DuckDB SQL against local/public Parquets + `fast-search graph-audit` / `audit_graph_schema` / `scout_split_entities` (`$HOME/Work/fast-silicon/.venv/bin/fast-search`) + `record-graph.json` WCC/edge-matrix checks.

## Prior Decisions & Tradeoffs

- **Foundational L2 Spines Before One-Off Dashboards:** Prioritize reusable join spines (S1 U.S. Code/CFR/OMB via RefSpec, S2 session-scoped `cd-118/119/120`, S3 `spicyentities-v2` election institutional roster, S4 reconnecting `>= 60/80` stranded oversight tables, S5 shared Stage-0 `FSEK0002` + RefSpec `definitions-bundle`) over isolated UI charts.
- **No Uncorroborated Name+State Auto-Merges:** Never merge business charters or election vendors on `(legal_name, state)` (`97.8%–98.8%` collision rate); require UEI/EIN/GLEIF-LEI corroboration with `>= 99%` blind-audit precision.
- **Three-Engine Split:** Keep `>= 2M`-edge OLAP/shrinkage/survival in DuckDB, local 1-hop relational/FTS5 lookups in SQLite, and zero-UBC calibrated discovery + 1–6 hop edge/browser BiBFS + `FSPG0001` witness packs in `fast-search`.

## Refactor Backlog

- `dd-d4js`: Fix `usps-district-tail-variance-fy21-fy26` 0-edge orphan (`93 -> 94`), unify duplicate SPD-15 URNs (`race-taxonomy-vintage` vs. `race-schema-vintage`), and wire `funder_ein` on `irs-990-election-grants-2021-2025`.
- `dd-ns9e`: Build session-scoped Congressional District Spine S2 (`dim-cd-118/119/120` `when`-guarded bridges, `mart_8` block-VAP Manski bounds with verified-zero VCU guard, and UF VEP denominator basis).
- `dd-qf60`: Acquire Tier-1 external companion datasets (`2026 EAVS crosswalk`, full `2022 ALFIN`, `EAC Voting System Certifications`) and Tier-2 federal election feeds (DOJ CRT, PRC `N2024-1`, USPS `IMb`, CISA `.gov`, OpenStates/NCSL, HAVA grants).
- Sibling federation spines tracked in `$HOME/Work/spicy-stack/.tickets/`: `dd-5kt6` (RefSpec S1/S4 concept export, U.S. Code merge, `>= 60/80` island reconnect), `dd-jbz0` (`spicyentities-v2` Spine S3 + `68` split federal agencies via RefSpec `agency-registry-*`), `dd-7oek` (Spine S5 `dad.spicygov.ai` allowlist + Stage-0 `FSEK0002`), and `$HOME/Work/fast-silicon/.tickets/dd-dvcx` (`fast-search ddk-pack federation`).
