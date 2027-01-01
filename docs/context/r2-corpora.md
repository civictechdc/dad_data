# R2 Buckets & Local Corpora Specialist Brief (`docs/context/r2-corpora.md`)

- **Owner:** `expert-r2-corpora` (persistent R2 & local corpora inventory, safe private-archive uploads, fail-closed duplicate/dead cleanup, and unintegrated-data ticket routing)
- **Last verified commit:** `bb17a02a` (2026-12-29)
- **Scope:** All 12 live Cloudflare R2 buckets (`~2.35 TiB`, `8.46M` objects), all `131` entries in local `$HOME/Work/corpora/` (incl. `non-spicyregs/`, `spicyregs/`, `32` domain-specific folders, `89` legacy experiment/supply folders, `eavs_big_harvests/`, `legiscan-gaits-pro-2007-2027/`, `private_voter_panel/`, `eavs_marts_and_odcs_2026/`), staged Wave 4C mirrors (`$HOME/.cache/dad-data-*`), and civic staging dirs under `$HOME/Work/`.
- **Related briefs:** [INDEX.md](INDEX.md) · [TRADEOFFS.md](TRADEOFFS.md) · [tools.md](tools.md) · [quality-publish.md](quality-publish.md) · [warehouse-harvester.md](warehouse-harvester.md) · [archaeology.md](archaeology.md)

## Mental Model

`expert-r2-corpora` maintains a verified map across all 12 Cloudflare R2 buckets and `$HOME/Work/corpora` + `$HOME/Work/` civic mirrors so unique election datasets are safely archived in private R2 (`dad-spicygov-raw`), unintegrated data is ticketed or routed to sibling repos, and duplicate/dead payloads are never removed without fail-closed proof and authorization.
Every R2 write uses `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client` and `assert_no_private_leaks`, keeping Ring-1 voter PII and restricted terms strictly out of public buckets.
Wave 4C uploaded and SHA-256 verified all `28` Wave 2/3 Parquet mirrors (`6.88 MiB`), promoted `2` zero-PII Silver tables additively (holding `4` legacy ES&S CVRs on P0 `"Unnamed: N"` contest leaks), deleted `76` verified canonical duplicate raw objects (`247.8 MiB`) in R2 with zero local disk deletes, reconciled `manifests/raw_archive_manifest.v1.json` to `0` drift (`14,088` data objects), and published release `1ec2addd...` live on `dad.spicygov.ai`.
All local deletes outside `dad_data`-exclusive paths are frozen behind cross-repo grep, sibling repo-owner allowlists, and explicit user sign-off; every approved action is logged to `$HOME/.cache/dad-data-r2-corpora/ledger.jsonl`.

## Architecture & Key Anchors

### Live Cloudflare R2 Bucket Map (12 Buckets, 2026-12-29)

| Bucket | Objects | Payload | Primary Role / Top Prefixes & Status |
| --- | ---: | ---: | --- |
| `dad-spicygov` | `4,219` | `0.97 GiB` | Live public `dad.spicygov.ai` (`ddk-catalogs/eavs-clc/current.json` -> `1ec2addd`, `06adff01`, `111` datasets); historical releases + saved `pointers/*.json`; `data/*` unref GC -> `serc3dd-xbi7` |
| `dad-spicygov-raw` | `21,521` | `214.48 GiB` | Private raw & Silver election archive (`14,088` data objs, `7,408` `silver*/` objs, `25` control-plane objs; `0` missing/`0` orphan manifest drift after Wave 4C; `28/28` Wave 2/3 mirrors live; `2` zero-PII Silver promotions + `76` verified raw dups / `247.8 MiB` deleted safely) |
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

### Wave 4C Executed R2 Receipts (`origin/main@06adff01`, Live Release `1ec2addd`)

- **Executed R2 receipts (`$HOME/.cache/dad-data-r2-corpora/ledger-wave4c-20261229.jsonl`, `113` leak-checked entries, `0` local disk deletes):**
  - **28/28 Wave 2/3 Parquet mirrors (`6.88 MiB`):** Uploaded (`27` net-new + `1` existing) to `r2://dad-spicygov-raw/raw/dad_data_mirrors/` and SHA-256 stream-verified; live in release `1ec2addd...`.
  - **Private Silver promotion (`wave4c_promotion_receipt.json`, `serc3dd-a0l5` closed):** Re-audited all `6` zero-PII candidates with `audit_silver_outputs.py`: promoted `2` clean Ring-0 tables (`356` rows, `53,377 B` + receipts: Porter IN vote centers GeoJSON, TX TLC CKAN metadata) additively to `silver/v1/` while holding `4` legacy `ess_cvr_xlsx` CVRs (`230,471` rows) fail-closed on P0 `cvr_meta_contest_leak` (`Unnamed: N` in `contest_name`, `1,185` rows / `93,159` votes -> `dd-mpud`). Release 3 seal (`release_ordinal = 3`) stayed untouched.
  - **Safe R2-only canonical dedup & manifest sync (`serc3dd-rxv2` closed):** Deleted `76` verified redundant `raw/` copies (`247.8 MiB`) while holding `305` copies (`1.11 GiB`) fail-closed (`144` lineage/catalog refs, `107` per-state `.odcs.json` sidecars, `29` protected mirrors, `19` enclave/lineage refs, `11` cross-county collisions, plus `2` same-county cross-axis mislabels: Kerr TX `Nov 2021` vs `2022 Runoff` and Brazoria TX `Rep` vs `Dem` poll). Reconciled & uploaded `manifests/raw_archive_manifest.v1.json` + `raw_fetch_report.json` (`14,088` data objects, `0` missing, `0` orphan, `assert_no_private_leaks` PASS).

### Local Corpora & Sibling Routing Highlights (`$HOME/Work/`)

- **Protected / hands-off:** `$HOME/Work/dad-data-compare/` (`213.95 GiB`, `IN-USE-DO-NOT-DELETE.txt`), `$HOME/Work/corpora/non-spicyregs/` (`~23 GiB`, `README.txt`; `11 GiB` `scorecards-expansion-20261004/` routed out of `dad_data` to sibling `spicy-stack` `ss-jo9y`, `dd-agec` closed — staging untouched!), `$HOME/Work/corpora/spicyregs/raw/` (`125 GB`), `$HOME/Work/corpora/private_voter_panel/` (`672 MiB`, Ring-1 PII enclave `chmod 700` + `.pepper.env`), `$HOME/Work/ct-raw-rescue/` (`1.10 GiB`), `$HOME/Work/ct-raw-mirror/` (`dr-xr-xr-x`).
- **Archived & tracked:** `legiscan-gaits-pro-2007-2027/` (archived in R2; `4` Gold mirrors staged -> `serc3dd-7x9s`), `scratch-geo-zip-cd119-20261226/` (archived in R2; Manski mirror staged -> `dd-ns9e`), `congress-legislators-term-dates-2026-10-05/` (`8` objs / `2.38 MiB` in R2; `dd-wy4b` deferred on Mike's PR scope), `eavs_marts_and_odcs_2026/` (`303`-file ODCS snapshot in R2 -> `serc3dd-c9m9`).
- **Key code anchors:** `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:R2Client`, `assert_no_private_leaks`, `tools/r2_silver_intake/r2_silver_intake/intake/pii_policy.py:PRIVATE_RESTRICTED_LICENSE`, `tools/r2_silver_intake/r2_silver_intake/cli/reconcile_raw_archive.py` (`989L`), `tools/r2_silver_intake/r2_silver_intake/cli/raw_disposition_taxonomy.py:build_r2_dedup_dryrun_plan` (`831L`), `tools/r2_silver_intake/r2_silver_intake/cli/private_silver_promotion.py:audit_private_silver_catalog` (`710L`), `tools/r2_silver_intake/r2_silver_intake/intake/tar_cvr_recovery.py:TarCvrRecoveryResult` (`847L`), `publish.py:whole_answer`, `read.py:MIRROR_KEY_RE`, `catalog.json`.

## Invariants & Gotchas

- **Cross-repo local-delete freeze (P0 guardrail):** NEVER delete any file or directory under `$HOME/Work/artifacts/` or `$HOME/Work/corpora/` outside `dad_data`-exclusive paths without (a) a cross-repo reference grep across sibling repos (e.g., `spicyentities-v2`, `spicy-stack`, `fast-silicon`, `congressional-tech`), (b) an explicit sibling repo-owner allowlist, and (c) explicit user authorization (`lsof`/inbound-symlink checks alone missed `spicyentities-v2` hardcoded local input paths during the 2026-12-29 safe-prune incident).
- **Zero secret / host-path leaks:** Load `R2_ADMIN_TOKEN` via `load_r2_token(..., env_file=Path.home() / "Work/spicy-stack/.env")` without printing it; run `assert_no_private_leaks` on every uploaded manifest/JSON; never upload scripts or docs containing literal local home paths (e.g., sanitize line 11 of `$HOME/Work/corpora/congress-legislators-term-dates-2026-10-05/STATUS.md` before any external PR under `dd-wy4b`, and exclude GPL-3.0 `gao-r-package-2026-09-29`).
- **Strict Ring-1 PII / enclave isolation:** Never upload `corpora/private_voter_panel/`, `.pepper.env`, raw voter rolls (`d6_voter_panel/`), or restricted datasets to any public bucket; keep Cumberland NJ 2024 CVR raw CSV blocked from non-CVR tabular intake while allowing its clean 16-col canonical CVR projection (`r2_dedup_dryrun_plan.json`).
- **Cross-axis SHA-256 mislabeling rule & manifest-coupled R2 deletes:** Never dedup identical SHA-256 files across distinct county, election-date, or party path tokens (upstream mislabeling signal, e.g. Kerr TX `Nov 2021` vs `2022 Runoff` and Brazoria TX `Rep` vs `Dem` poll); never delete raw keys in `dad-spicygov-raw` without checking `silver_lineage.v1.json`, `silver_catalog.v1.json`, `silver_private_catalog.v1.json`, `parquet_to_raw_lineage.v1.json`, `sources/`, and `oracle.py` followed by `reconcile_raw_archive.py --upload`. On `r2://fast-search-bundles` (`dd-mu9e`, owned by `fast-silicon`), NEVER delete shared `segments/` objects without parsing active release manifests, and require a live Cloudflare route check + Mike authorization before pruning `fiqa50k/` + `releases/` (`49.81 MiB`).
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

- **Silver Release 4 & cross-axis mislabeling automation (`dd-mpud`):** Bundle the staged 14-table Wave D candidate (`$HOME/.cache/dad-data-wave-d-backfill/candidate/`) + re-parsed 4 held `ess_cvr_xlsx` CVRs into an atomic `publish_silver_release.py` Release 4 (`release_ordinal = 4`), and automate county/election/party cross-axis SHA-256 collision detection in `raw_disposition_taxonomy.py` (adjudicating Kerr TX and Brazoria TX).
- **Deferred / sibling-routed disposition:** `dd-wy4b` open for Tier-2 GAO/CRS PDFs (House term dates live in `1ec2addd...`; PR scope deferred on `mikewolfd/congress-legislators` + `STATUS.md:11` sanitize + GPL-3.0 `gao-r-package` exclusion); `dd-agec` closed -> `spicy-stack` `ss-jo9y`; `dd-mu9e` closed -> `fast-silicon`; `serc3dd-{rxv2,a0l5,43u2,7x9s}` and `dd-{ns9e,3pnb,bn95,vcjs,gi9y}` closed on `1ec2addd...`.
- **Bounded public rollback GC & held local reclamation (behind Cross-Repo Local-Delete Freeze):** `serc3dd-xbi7` (`dad-spicygov` `458` unref `data/*` blobs), `dd-zf0x` (`9` rollback-pinned `ddk-row-search` hashes), `dd-1x2l` (`spicy-regs` legacy staging), and held local dirs (`serc3dd-c9m9`, `dd-3c5v`, `dd-w33m`, `dd-rqnr`, `dd-6rj2`, `dd-79bz` — zero deletes without cross-repo grep + sibling allowlist + explicit user approval).
- **Historical Pass 1 / Pass 2 / Pass 2b totals (2026-12-29):** Archived `313` objects (`1.42 GiB`) to private `dad-spicygov-raw`; cleaned `254` zero-ref R2 orphans (`562.5 MiB`) and verified local duplicates (`72.85 GiB` reclaimed prior to enforcing the Cross-Repo Local-Delete Freeze).
