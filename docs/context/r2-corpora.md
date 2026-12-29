# R2 Buckets & Local Corpora Specialist Brief (`docs/context/r2-corpora.md`)

- **Owner:** `expert-r2-corpora` (persistent R2 & local corpora inventory, safe private-archive uploads, fail-closed duplicate/dead cleanup, and unintegrated-data ticket routing)
- **Last verified commit:** `8b31d4b` (2026-12-29)
- **Scope:** All 12 live Cloudflare R2 buckets (`~2.35 TiB`, `8.46M` objects), all `131` entries in local `$HOME/Work/corpora/` (incl. `non-spicyregs/`, `spicyregs/`, `32` domain-specific folders, `89` legacy experiment/supply folders, `eavs_big_harvests/`, `legiscan-gaits-pro-2007-2027/`, `private_voter_panel/`, `eavs_marts_and_odcs_2026/`), staged Wave 4C mirrors (`$HOME/.cache/dad-data-*`), and civic staging dirs under `$HOME/Work/`.
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md) · [warehouse-harvester.md](warehouse-harvester.md) · [archaeology.md](archaeology.md)

## Mental Model

`expert-r2-corpora` maintains a verified map across all 12 Cloudflare R2 buckets and `$HOME/Work/corpora` + `$HOME/Work/` civic mirrors so unique election datasets are safely archived in private R2 (`dad-spicygov-raw`), unintegrated data is ticketed or routed to sibling repos, and duplicate/dead payloads are never removed without fail-closed proof and authorization.
Every R2 write uses `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client` and `assert_no_private_leaks`, keeping Ring-1 voter PII and restricted terms strictly out of public buckets.
Wave 1B–3C produced read-only dry-run audit plans (`0` live R2 mutations) and `28` locally staged Gold/panel mirrors (`6.88 MiB`) awaiting explicit Wave 4C upload/publish authorization.
All local deletes outside `dad_data`-exclusive paths are frozen behind cross-repo grep, sibling repo-owner allowlists, and explicit user sign-off; every approved action is logged to `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl`.

## Architecture & Key Anchors

### Live Cloudflare R2 Bucket Map (12 Buckets, 2026-12-29)

| Bucket | Objects | Payload | Primary Role / Top Prefixes & Status |
| --- | ---: | ---: | --- |
| `dad-spicygov` | `4,060` | `0.93 GiB` | Live public `dad.spicygov.ai` (`ddk-catalogs/eavs-clc/current.json` -> `3de84c1f`); `33` historical releases (`148.3 MiB`); `data/*` (`801.8 MiB`, `458` unref vs live -> `serc3dd-xbi7`) |
| `dad-spicygov-raw` | `21,550` | `214.74 GiB` | Private raw & Silver election archive (`raw/fetched-tier-bc/` `190.5 GiB`, `silver/v1/` `18.68 GiB` / `6,554` objs / `0` orphans, `raw/dad_data_mirrors/` `4.46 GiB`, `silver_private/v1/` `1.87 GiB`, plus Pass 1+2 uploads: `raw/legiscan-gaits-pro-2007-2027/`, `raw/census-cd-zcta-crosswalks-2026/`, `raw/congress-legislators-term-dates-2026-10-05/` `8` objs / `2.38 MiB`, `raw/eavs_marts_and_odcs_2026/`) |
| `spicy-regs` | `5,968,996` | `1,395.34 GiB` | Public `data.spicygov.ai` & SpicyRegs lake (`1c306c21`, `394` tables, incl. `91` scorecard publishers / `913,479` ratings; legacy `staging/`/`archive/`/`qualification/` -> `dd-1x2l`) |
| `congressional-tech-raw` | `2,459,368` | `701.86 GiB` | Congressional Tech raw CAS (`bodies/`, `lake/`, `ddk-catalogs/congressional-tech/current.json` -> `b0795bdf`) |
| `congressional-tech-runtime` | `277` | `13.35 GiB` | `spicyengine/embeddings/` (`10.74 GiB`) + `runtime/docspec/` (`2.94 GiB`) |
| `fast-search-bundles` | `154` | `8.97 GiB` | `fast-search` segment bundles (`ct/`, `courts-2.5m/`, `congress-bills-422k/`, `fiqa50k/`+`releases/` `49.81 MiB` canaries) — **routed out of `dad_data` to `fast-silicon`** (`dd-mu9e` closed) |
| `ddk-row-search` | `1,841` | `7.58 GiB` | Live row-search indexes (`eavs-clc` `32/32` live; `61` non-rollback orphans deleted Pass 2b; `9` rollback-pinned hashes remain -> `dd-zf0x`) |
| `spicy-regs-raw` | `150` | `6.80 GiB` | Private raw captures (`records/{irs-form990,sec-edgar}`, `files/`, active `greedy-bigbang-20261229/` — hands off!) |
| `refspec-pinned-inputs` | `377` | `5.08 GiB` | RefSpec SHA-256 content-addressed pinned inputs (`sha256/`) |
| `ddk-row-search-staging` | `927` | `1.26 GiB` | Staging mirror (`59` zero-ref `refspec/` orphans deleted Pass 2; remaining `927` objs byte-identical to `ddk-row-search` -> `dd-zf0x`) |
| `spicyentities-ledger` | `13` | `0.33 GiB` | `spicyentities-ledger/sha256/` entity provenance ledger |
| `civictechdc-spicy-regs-ddk` | `1,296` | `0.03 GiB` | `ddk-catalogs/civictechdc-spicy-regs/current.json` (`57135d2e`) |

### Wave 1B–3C Dry-Run Receipts & Staged Wave 4C Mirrors (`origin/main@8b31d4b`)

- **Wave 1B dry-run receipts (`0` live R2 mutations, `$HOME/.cache/dad-data-r2-corpora/`):**
  - `private_silver_promotion_dryrun.json` (`private_silver_promotion.py` `710L`, `serc3dd-a0l5`): `425` catalog tables audited -> **`6` `promote_candidate`** (`4` CVR, `1` GeoJSON, `1` tabular; `230,827` rows, `470 KiB`), `54` `hold_explicit_review`, `337` `ring1_permanent_block`, `27` `excluded_superseded_or_control`, `1` `excluded_out_of_scope_pdf`.
  - `r2_dedup_dryrun_plan.json` (`raw_disposition_taxonomy.py` `831L`, `reconcile_raw_archive.py` `989L`, `serc3dd-rxv2`): **`374` missing manifest keys** (`raw/dad_data_mirrors/` `61`, `raw/legiscan-gaits-pro-2007-2027/` `287`, `raw/census-cd-zcta-crosswalks-2026/` `17`, `raw/congress-legislators-term-dates-2026-10-05/` `8`, `raw/eavs_marts_and_odcs_2026/` `1`) + `1` stale `README.md` reconcilable to `0` drift; **`248` confirmed canonical duplicate groups** (`381` copies, **`1.35 GiB`**); **`11` mislabeled cross-county collision holds** (`12` copies, `576.7 MiB`); `2` recoverable `.tar.gz` CVRs; Cumberland NJ 2024 CVR `ADDRESS:Street` adjudicated as candidate name (`Joann Thompson Street`) while raw CSV stays blocked from non-CVR tabular intake and 16-col canonical CVR projection is clean.
- **`28` locally staged Wave 2/3 mirrors (`6.88 MiB`, awaiting Wave 4C authorized upload to `r2://dad-spicygov-raw/raw/dad_data_mirrors/`):**
  - `$HOME/.cache/dad-data-panel-k11/` (`7` files, `0.05 MiB`: ME/UT/NV-Washoe `k>=11`), `dad-data-wave2a/stage/` (`4` files, `0.23 MiB`: Silver-to-Gold CVR/ENR/coverage), `dad-data-wave2b/` (`7` files, `0.66 MiB`: curated Silver topics), `dad-data-wave2c/` (`5` files, `5.31 MiB`: CD-ZCTA Manski + `4` LegiScan Gold), `dad-data-wave3b/` (`3` files, `0.54 MiB`: FEC/IRS/FJC), `dad-data-wave3c/` (`2` files, `0.10 MiB`: CISA `.gov`/OpenStates).

### Local Corpora & Sibling Routing Highlights (`$HOME/Work/`)

- **Protected / hands-off:** `$HOME/Work/dad-data-compare/` (`213.95 GiB`, `IN-USE-DO-NOT-DELETE.txt`), `$HOME/Work/corpora/non-spicyregs/` (`~23 GiB`, `README.txt`; `11 GiB` `scorecards-expansion-20261004/` routed out of `dad_data` to sibling `spicy-stack` `ss-jo9y`, `dd-agec` closed — staging untouched!), `$HOME/Work/corpora/spicyregs/raw/` (`125 GB`), `$HOME/Work/corpora/private_voter_panel/` (`672 MiB`, Ring-1 PII enclave `chmod 700` + `.pepper.env`), `$HOME/Work/ct-raw-rescue/` (`1.10 GiB`), `$HOME/Work/ct-raw-mirror/` (`dr-xr-xr-x`).
- **Archived & tracked:** `legiscan-gaits-pro-2007-2027/` (archived in R2; `4` Gold mirrors staged -> `serc3dd-7x9s`), `scratch-geo-zip-cd119-20261226/` (archived in R2; Manski mirror staged -> `dd-ns9e`), `congress-legislators-term-dates-2026-10-05/` (`8` objs / `2.38 MiB` in R2; `dd-wy4b` deferred on Mike's PR scope), `eavs_marts_and_odcs_2026/` (`303`-file ODCS snapshot in R2 -> `serc3dd-c9m9`).
- **Key code anchors:** `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client`, `assert_no_private_leaks`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`, `tools/r2_silver_intake/r2_silver_intake/cli/reconcile_raw_archive.py` (`989L`), `tools/r2_silver_intake/r2_silver_intake/cli/raw_disposition_taxonomy.py:build_r2_dedup_dryrun_plan` (`831L`), `tools/r2_silver_intake/r2_silver_intake/cli/private_silver_promotion.py:audit_private_silver_catalog` (`710L`), `tools/r2_silver_intake/r2_silver_intake/intake/tar_cvr_recovery.py:TarCvrRecoveryResult` (`847L`), `publish.py:whole_answer`, `read.py:MIRROR_KEY_RE`, `catalog.json`.

## Invariants & Gotchas

- **Cross-repo local-delete freeze (P0 guardrail):** NEVER delete any file or directory under `$HOME/Work/artifacts/` or `$HOME/Work/corpora/` outside `dad_data`-exclusive paths without (a) a cross-repo reference grep across sibling repos (e.g., `spicyentities-v2`, `spicy-stack`, `fast-silicon`, `congressional-tech`), (b) an explicit sibling repo-owner allowlist, and (c) explicit user authorization (`lsof`/inbound-symlink checks alone missed `spicyentities-v2` hardcoded local input paths during the 2026-12-29 safe-prune incident).
- **Zero secret / host-path leaks:** Load `R2_ADMIN_TOKEN` via `load_r2_token(..., env_file=Path.home() / "Work/spicy-stack/.env")` without printing it; run `assert_no_private_leaks` on every uploaded manifest/JSON; never upload scripts or docs containing literal local home paths (e.g., sanitize line 11 of `$HOME/Work/corpora/congress-legislators-term-dates-2026-10-05/STATUS.md` before any external PR under `dd-wy4b`, and exclude GPL-3.0 `gao-r-package-2026-09-29`).
- **Strict Ring-1 PII / enclave isolation:** Never upload `corpora/private_voter_panel/`, `.pepper.env`, raw voter rolls (`d6_voter_panel/`), or restricted datasets to any public bucket; keep Cumberland NJ 2024 CVR raw CSV blocked from non-CVR tabular intake while allowing its clean 16-col canonical CVR projection (`r2_dedup_dryrun_plan.json`).
- **Manifest-coupled R2 deletes & `fast-search-bundles` refcount rule:** Never delete raw keys in `dad-spicygov-raw` without coordinated `raw_archive_manifest.v1.json` + `silver_lineage.v1.json` + oracle updates (`serc3dd-rxv2`); on `r2://fast-search-bundles` (`dd-mu9e`, owned by `fast-silicon`), NEVER delete shared `segments/` objects without parsing active release manifests, and require a live Cloudflare route check + Mike authorization before pruning `fiqa50k/` + `releases/` (`49.81 MiB`).
- **Public rollback safety & audit ledger:** `dad-spicygov` keeps `26` `pointers/*.json` and `33` releases for `publish.py --restore` (`serc3dd-xbi7`); log every approved upload/delete/ticket to `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl` (never committed to git).

## DI Seams & Test Surface

- **Brief & ticket hygiene:**
  - `python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"`
  - `python3 -S -B .agents/skills/dad-data-ticket-triage/scripts/tk_cluster.py hygiene --repo-root "$HOME/Work/dad_data" && TICKETS_DIR="$HOME/Work/dad_data/.tickets" tk dep cycle`
- **R2 reconciliation, disposition & promotion checks:**
  - `EAVS_REQUIRE_DDK_QUALITY=1 uv run --directory tools/r2_silver_intake --locked pytest tests/test_raw_invalid_inventory.py tests/test_raw_lineage.py tests/test_raw_disposition_and_dedup.py tests/test_private_silver_promotion.py tests/test_tar_cvr_recovery.py`
- **Live bucket usage probe:** `GET /client/v4/accounts/{account_id}/r2/buckets/{bucket}/usage` returns exact object counts & payload sizes in 12 API calls.

## Prior Decisions & Tradeoffs

| Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence |
| --- | --- | --- | --- |
| Wave 1B R2 dedup & promotion | Generate read-only dry-run JSON plans (`0` live mutations) pending explicit Wave 4C sign-off | Direct R2 deletes/promotions — risks breaking manifests, oracle refs, or Ring-1 enclaves | `tools/r2_silver_intake/r2_silver_intake/cli/raw_disposition_taxonomy.py:build_r2_dedup_dryrun_plan` |
| Sibling-owned corpora (`dd-agec`, `dd-mu9e`) | Close in `dad_data` and route to `spicy-stack` (`ss-jo9y`) / `fast-silicon` (`SEARCH_BUCKET`), leaving local & R2 data untouched | Mutating sibling-owned buckets or staging dirs from `dad_data` — violates cross-repo ownership & safety | `dd-agec` / `dd-mu9e` |
| House term-dates (`dd-wy4b`) | Keep archived in private R2 (`2.38 MiB`) and defer PR pending Mike's `15`- vs `52`-edit choice + `STATUS.md:11` sanitization | Opening external PR unasked or leaking tilde-home path — violates zero-leak & push rules | `dd-wy4b` |
| Local cleanup boundary | Enforce Cross-Repo Local-Delete Freeze (grep + sibling allowlist + user sign-off) | Relying solely on `lsof` + inbound symlinks — missed `spicyentities-v2` hardcoded inputs on 2026-12-29 | `$HOME/.cache/dad-data-r2-corpora/ledger-safe-prune-20261229.jsonl` |

## Refactor Backlog

- **Wave 4C authorized upload & live publish (`28` staged mirrors = `6.88 MiB`):** Upload locally staged mirrors and rehearse/publish for `serc3dd-43u2`, `serc3dd-7x9s`, `dd-ns9e`, `dd-3pnb`, `dd-bn95`, `dd-vcjs`, `dd-gi9y`, and `dd-mpud` (now unblocked).
- **Wave 4C authorized R2 manifest/dedup/promotion sign-off:** Apply `serc3dd-rxv2` (`374` manifest drift + `248` canonical dup groups / `1.35 GiB`, holding `11` mislabeled cross-county collisions) and `serc3dd-a0l5` (`6` verified private-Silver promote candidates).
- **Deferred / sibling-routed disposition:** `dd-wy4b` open/deferred on Mike's PR-scope choice (`mikewolfd/congress-legislators@753b363` / `edbc8ac`, `20`-row headerless `crecb-passages.tsv`, `STATUS.md:11` sanitize, GPL-3.0 `gao-r-package` excluded); `dd-agec` closed -> `spicy-stack` `ss-jo9y`; `dd-mu9e` closed -> `fast-silicon`.
- **Bounded public rollback GC & held local reclamation (behind Cross-Repo Local-Delete Freeze):** `serc3dd-xbi7` (`dad-spicygov` `458` unref `data/*` blobs), `dd-zf0x` (`9` rollback-pinned `ddk-row-search` hashes), `dd-1x2l` (`spicy-regs` legacy staging), and held local dirs (`serc3dd-c9m9`, `dd-3c5v`, `dd-w33m`, `dd-rqnr`, `dd-6rj2`, `dd-79bz` — zero deletes without cross-repo grep + sibling allowlist + explicit user approval).
- **Historical Pass 1 / Pass 2 / Pass 2b totals (2026-12-29):** Archived `313` objects (`1.42 GiB`) to private `dad-spicygov-raw`; cleaned `254` zero-ref R2 orphans (`562.5 MiB`) and verified local duplicates (`72.85 GiB` reclaimed prior to enforcing the Cross-Repo Local-Delete Freeze).
