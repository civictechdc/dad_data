# R2 Buckets & Local Corpora Specialist Brief (`docs/context/r2-corpora.md`)

- **Owner:** `expert-r2-corpora` (persistent R2 & local corpora inventory, safe private-archive uploads, fail-closed duplicate/dead cleanup, and unintegrated-data ticket routing)
- **Last verified commit:** `2ebbdfd` (2026-12-29)
- **Scope:** All 12 live Cloudflare R2 buckets (`~2.35 TiB`, `8.46M` objects), local `$HOME/Work/corpora/` (incl. `non-spicyregs/`, `spicyregs/`, `eavs_big_harvests/`, `legiscan-gaits-pro-2007-2027/`, `private_voter_panel/`, `eavs_marts_and_odcs_2026/`), and civic raw mirrors under `$HOME/Work/` (`dad-data-compare/`, `scratch-geo-zip-cd119-20261226/`, `ct-raw-mirror/`, `ct-raw-rescue/`, `ddk-index-rebuild-2026-12-27/`, `ddk-survey-*`).
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md) · [warehouse-harvester.md](warehouse-harvester.md) · [archaeology.md](archaeology.md)

## Mental Model

`expert-r2-corpora` maintains a verified map across all 12 Cloudflare R2 buckets and `$HOME/Work/corpora` + `$HOME/Work/` civic raw mirrors so unique election datasets are safely archived in private R2 (`dad-spicygov-raw`), unintegrated data is diagnosed and ticketed for owning pods, and provably duplicate or zero-reference dead payloads are cleaned up safely.
Every R2 write uses `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client` and `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:assert_no_private_leaks`, keeping Ring-1 voter PII and restricted terms strictly out of public buckets.
Before any local or R2 delete, this specialist proves byte-for-byte SHA-256/MD5 equality against a live verified survivor (or zero references across all live catalog pointers, manifests, inbound symlinks, running processes, and 7 sibling repos) and logs every upload, delete, and ticket to `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl`.
Protected holdings (`dad-data-compare/IN-USE-DO-NOT-DELETE.txt`, `corpora/non-spicyregs/README.txt`, `corpora/spicyregs/`, `corpora/private_voter_panel/`, `ct-raw-rescue/`, active sibling DAG prefixes, and live `current.json` / rollback pointers) are strictly hands-off.

## Architecture & Key Anchors

### Live Cloudflare R2 Bucket Map (12 Buckets, 2026-12-29)

| Bucket | Objects | Payload | Primary Role / Top Prefixes & Status |
| --- | ---: | ---: | --- |
| `dad-spicygov` | `4,060` | `0.93 GiB` | Live public `dad.spicygov.ai` (`ddk-catalogs/eavs-clc/current.json` -> `3de84c1f`); 33 historical releases (`148.3 MiB`); `data/*` (`801.8 MiB`, `458` unref vs live `580.2 MiB`); stray root `releases/69ccfa10...` (`134` objs, `4.62 MiB`) deleted Pass 1 |
| `dad-spicygov-raw` | `21,523` | `214.07 GiB` | Private raw & Silver election archive (`raw/fetched-tier-bc/` `190.5 GiB`, `silver/v1/` `18.68 GiB` / `6,554` objs / `0` orphans, `raw/dad_data_mirrors/` `4.46 GiB` / `45` objs, `silver_private/v1/` `1.87 GiB`, `raw/tier-bc-harvests/` `1.83 GiB`, `companions-cache/` `756 MiB`, plus Pass 1 uploads `raw/legiscan-gaits-pro-2007-2027/` & `raw/census-cd-zcta-crosswalks-2026/`) |
| `spicy-regs` | `5,968,996` | `1,395.34 GiB` | Public `data.spicygov.ai` & SpicyRegs lake (`ddk-catalogs/{federation,refspec,spicy-regs,spicyentities}/current.json`) |
| `congressional-tech-raw` | `2,459,368` | `701.86 GiB` | Congressional Tech raw CAS (`bodies/`, `lake/`, `ddk-catalogs/congressional-tech/current.json`) |
| `congressional-tech-runtime` | `277` | `13.35 GiB` | `spicyengine/embeddings/` (`10.74 GiB`) + `runtime/docspec/` (`2.94 GiB`) |
| `fast-search-bundles` | `154` | `8.97 GiB` | `fast-search` segment bundles (`ct/`, `courts-2.5m/`, `ct-*`, `congress-bills-422k/`, `fiqa50k/`) |
| `ddk-row-search` | `1,902` | `7.93 GiB` | Live row-search indexes (`eavs-clc` `32/32` hashes live; `congressional-tech` `9` unref `336 MiB`, `spicyentities` `3` unref `297 MiB`, `refspec` `4` unref `202 MiB`) |
| `spicy-regs-raw` | `150` | `6.80 GiB` | Private raw captures (`records/{irs-form990,sec-edgar}`, `files/`, active `greedy-bigbang-20261229/` — hands off!) |
| `refspec-pinned-inputs` | `377` | `5.08 GiB` | RefSpec SHA-256 content-addressed pinned inputs (`sha256/`) |
| `ddk-row-search-staging` | `986` | `1.45 GiB` | Staging row-search indexes (`congressional-tech/`, `refspec/`, `spicyentities-v0/`) |
| `spicyentities-ledger` | `13` | `0.33 GiB` | `spicyentities-ledger/sha256/` entity provenance ledger |
| `civictechdc-spicy-regs-ddk` | `1,296` | `0.03 GiB` | `ddk-catalogs/civictechdc-spicy-regs/current.json` (`57135d2e`) |

### Local Corpora & Civic Raw Mirrors (`$HOME/Work/`)

| Path | Size | Status & Disposition |
| --- | ---: | --- |
| `$HOME/Work/dad-data-compare/` | `213.95 GiB` | **Protected (`IN-USE-DO-NOT-DELETE.txt`)** — release-10/11/12/41/42/43 + `port/` (`72.1 GiB`); hands off until release hold lifts (`serc3dd-c9m9`) |
| `$HOME/Work/corpora/supply-2026-09-02/` & `fork-execution-2026-09-21/` | `104.31 GiB` | Historical SpicyRegs supply/receipts (`90.04 GiB` + `14.28 GiB`); preserved sibling holdings |
| `$HOME/Work/corpora/non-spicyregs/` | `22.3 GiB+` | **Protected (`README.txt`)** — `raw/` (`3,458` verified RefSpec vocab/research objects, `VERIFIED.json`), `output/{packages,recovery,code-triage,organization,research,experiments}` + 705 corpus symlinks; zero `dad_data` election overlap |
| `$HOME/Work/corpora/spicyregs/` | Large CAS | **Protected** — central SpicyRegs `raw/` (`110,095` receipts, `VERIFIED.json`) + `output/` |
| `$HOME/Work/scratch-geo-zip-cd119-20261226/` | `5.80 GiB` | ZIP-to-CD119 study (`raw/{baf116,c2010,pl}`, `geo.duckdb`); 7 unique compact CD/ZCTA + HUD audit files (`63.78 MiB`) uploaded to `r2://dad-spicygov-raw/raw/census-cd-zcta-crosswalks-2026/` (`dd-ns9e`, `serc3dd-c9m9`) |
| `$HOME/Work/corpora/legiscan-gaits-pro-2007-2027/` | `1.18 GiB` | **High-value unintegrated:** 144.5M rows across 52 jurisdictions (2007–2027), 71,053 election bills (12,221 enacted), 22,830-legislator crosswalk, 3,621 full 2025–2026 bill texts; 277 clean Parquets/metadata (`699.57 MiB`) archived to private R2 Pass 1 (`serc3dd-7x9s`, `serc3dd-c9m9`) |
| `$HOME/Work/corpora/private_voter_panel/` | `672 MiB` | **Ring-1 PII enclave (chmod 700, `.pepper.env`)** — active input to `tools/nc_mail_arrival/reingest_nc_mail_dates.py` & `spicyentities-v2`; NEVER upload publicly, NEVER delete |
| `$HOME/Work/ct-raw-rescue/` & `ct-raw-mirror/` | `1.10 GiB` / `53 KiB` | `ct-raw-rescue` (`226` blobs) referenced by `congressional-tech` docs; `ct-raw-mirror` (`5` files, `dr-xr-xr-x` locked, exact in `congressional-tech-raw`) kept read-only |
| `$HOME/Work/corpora/eavs_big_harvests/` | `1.35 MiB` (was `2.52 GiB`) | **Pass 1 cleaned:** `2,392` SHA-256-verified R2 duplicate files (`2,569.19 MiB`) deleted; `48` unique `_scripts/` files (`1.35 MiB`) retained (`serc3dd-c9m9`) |
| `$HOME/Work/corpora/hud-usps-crosswalks-2026q3/` | `0 B` (was `12.35 MiB`) | **Pass 1 cleaned:** `24/24` SHA-256-verified duplicates in `r2://dad-spicygov-raw/companions-cache/hud-usps-crosswalks-2026q3/` deleted |
| `$HOME/Work/corpora/eavs_marts_and_odcs_2026/` | `15 MiB` | Dec 19 W7-F `odcs_catalog/` + 408 symlinks into `eavs_clc/data/` (17 broken); 0 repo refs (`serc3dd-c9m9`) |

### Key Code & Control-Plane Anchors

- R2 auth, pacing, hashing, leak guard: `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:load_r2_token`, `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:DEFAULT_ACCOUNT_ID`, `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client`, `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:assert_no_private_leaks`, `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:sha256_and_md5_file`, `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:MAX_SINGLE_PUT_BYTES`.
- Privacy & reconciliation: `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`, `tools/r2_silver_intake/r2_silver_intake/cli/reconcile_raw_archive.py`, `tools/r2_silver_intake/r2_silver_intake/cli/build_raw_invalid_inventory.py`, `tools/r2_silver_intake/r2_silver_intake/cli/build_silver_gold_rollups.py:build_rollups_from_local_files`.
- Public catalog & mirror contracts: `publish.py:whole_answer`, `read.py:MIRROR_KEY_RE`, `catalog.json`.

## Invariants & Gotchas

- **Zero secret / host-path leaks:** Load `R2_ADMIN_TOKEN` via `load_r2_token(..., env_file=Path.home() / "Work/spicy-stack/.env")` without printing it; run `assert_no_private_leaks` on every uploaded manifest/JSON; never upload local scripts/manifests containing literal home paths (e.g., local LegiScan `MANIFEST.json` and `.py` scripts were excluded in Pass 1 for this reason).
- **Strict Ring-1 PII / enclave isolation:** Never upload `corpora/private_voter_panel/`, `.pepper.env`, raw voter rolls (`d6_voter_panel/`), or restricted datasets to any public bucket; Cumberland NJ 2024 CVR (`votedatabase_cvr_mirror/nj/2024__cumberland__CumberlandNJ2024CVR.csv.gz`) carries an `ADDRESS:Street` PII flag in `votedatabase_mirror_audit.json` and must remain blocked from public Silver.
- **Manifest-coupled R2 raw duplicates:** `dad-spicygov-raw` holds `264` internal ETag+size duplicate groups (`1.88 GiB` redundant, incl. Riverside CA misfiled as Cameron TX `483 MiB`) and `118` invalid raw objects (`1.76 GiB`), but `manifests/raw_archive_manifest.v1.json`, `silver_lineage.v1.json`, and `oracle.py`/`gold_bridge_dedup.py` reference those keys—never delete raw keys in `dad-spicygov-raw` without coordinated manifest + oracle updates (`serc3dd-rxv2`).
- **Protect active holds, symlinks, and sibling processes:** Respect `dad-data-compare/IN-USE-DO-NOT-DELETE.txt`, `corpora/non-spicyregs/README.txt`, read-only `dr-xr-xr-x` mirrors (`ct-raw-mirror`), and active processes (`spicyentities-v2 build-canary` in `$HOME/Work/artifacts/spicyentities-v2-ga-20261228`, `bigbang` DAGs writing `r2://spicy-regs-raw/greedy-bigbang-20261229/`).
- **Public rollback safety:** `dad-spicygov` keeps `26` `pointers/*.json` and `33` releases for `publish.py --restore`; do not prune `data/*` (`458` unreferenced vs live `3de84c1f`, `580.2 MiB`) until a reachability sweep covers all retained rollback pointers (`serc3dd-xbi7`).
- **Audit ledger:** Every upload, delete, and ticket is recorded as JSONL in `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl` (never committed to git).

## DI Seams & Test Surface

- **Brief & ticket hygiene:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data" && TICKETS_DIR="$HOME/Work/dad_data/.tickets" tk dep cycle`
- **R2 client & reconciliation checks:**
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest tests/test_raw_invalid_inventory.py tests/test_raw_lineage.py`
- **Live bucket usage probe:** `GET /client/v4/accounts/{account_id}/r2/buckets/{bucket}/usage` returns exact object counts & payload sizes in 12 API calls (avoiding full object scans on 8.4M-object `spicy-regs` / `congressional-tech-raw`).

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Pass 1 local duplicate cleanup | Delete `2,416` SHA-256-verified duplicate files (`2.52 GiB`) in `hud-usps-crosswalks-2026q3` & `eavs_big_harvests`; retain `48` unique `_scripts/` (`1.35 MiB`) | Whole-folder `rm -rf` — would destroy unbacked harvest scripts and violate fail-closed proof | `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl` |
| Pass 1 R2 private archiving | Upload `277` clean LegiScan Parquets/metadata (`699.57 MiB`) + `7` Census CD/ZCTA files (`63.78 MiB`) + clean manifests to private `dad-spicygov-raw` | Uploading raw `MANIFEST.json` / `.py` scripts — contained literal local home paths; uploading to public `dad-spicygov` — violates license review gate | `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:assert_no_private_leaks` |
| Stray `dad-spicygov` release cleanup | Delete `134` objects (`4.62 MiB`) under root `releases/69ccfa10...` after proving 0 refs across 27 pointers, federation, & 7 repos | Deleting historical `ddk-catalogs/eavs-clc/releases/*` or `data/*` — could break `publish.py --restore` without retention policy | `serc3dd-xbi7` |
| `dad-spicygov-raw` internal duplicates | File `serc3dd-rxv2` for manifest-coordinated dedup instead of direct R2 deletes | Direct R2 delete — breaks `raw_archive_manifest.v1.json`, `silver_lineage.v1.json`, and `gold_bridge_dedup.py` | `serc3dd-rxv2` |

## Refactor Backlog

- **`serc3dd-7x9s` (P2, `expert-ingestion`):** Integrate LegiScan GAITS Pro 2007–2027 (`r2://dad-spicygov-raw/raw/legiscan-gaits-pro-2007-2027/`, 71,053 election bills, 65,955 rollcalls, 22,830-legislator crosswalk) after license/attribution check.
- **`serc3dd-43u2` (P2, `expert-silver-tools`):** Surface unintegrated public Silver families (`tar_bundle` 34.8M rows, `tabular` 895.6M rows, `geojson` 4.8M rows, `excel` 6.5M rows, `pdf_reports` tables, `710` pre-normalized tables) into deterministic Tier-C Gold rollups.
- **`serc3dd-rxv2` (P2, `expert-silver-tools`):** Reconcile `raw_archive_manifest.v1.json` drift (`45` `raw/dad_data_mirrors/` keys + new `raw/legiscan-*` & `raw/census-*` prefixes), ingest 2 recoverable `.tar.gz` CVRs, and manifest-dedup `1.88 GiB` of internal duplicates.
- **`serc3dd-a0l5` (P2, `expert-silver-tools`):** Triage `10,256` unverified/unmapped raw objects (`108.8 GiB`) in `dad-spicygov-raw`, confirm Cumberland NJ CVR PII block, and review `silver_private/v1/` (`425` tables, `1.83 GiB`) zero-PII candidates.
- **`serc3dd-xbi7` (P3, `expert-quality-publish`):** Add bounded rollback retention and reachability-gated GC for `dad-spicygov` (`33` historical releases, `458` unreferenced `data/*` blobs = `580.2 MiB`).
- **`serc3dd-c9m9` (P3, `expert-silver-tools`):** Bundle/archive LegiScan `3,621` 2025–2026 bill text docs + unique `scratch-geo` BAFs, and retire held local workspaces (`dad-data-compare` `214 GiB` once hold clears, `eavs_marts_and_odcs_2026` `15 MiB`).
- **Pass 1 Totals (2026-12-29):** Uploaded `286` objects (`763.35 MiB` incl. manifests, MD5+size verified) to private `dad-spicygov-raw`; deleted `134` stray R2 objects (`4.62 MiB`) from `dad-spicygov/releases/` and `2,416` SHA-256-verified local duplicates (`2,581.54 MiB` = `2.52 GiB`); filed `6` deduplicated `r2-corpora` tickets + enriched `dd-ns9e`.
