# Code Style Guide (`dad_data`)

Engineering style and design standards for human contributors and AI coding agents working in `dad_data`.

> **Core Thesis:** Optimize for **accurate, transparent election data delivered safely and reproducibly**. Apply Kent Beck's XP simple design, narrow 80/20 dependency-injection seams, fail-closed privacy and integrity boundaries, humane developer ergonomics (DX), and low context-hunting cost for coding agents (LLMX).

---

## 1. Mission, XP Craft & User Value First

Every change serves the **3-Rule Data Integrity Mandate** (canonical text in [`README.md`](../README.md#show-the-data-and-show-where-it-is-inconsistent)):

1. **Show what was filed.** Keep conflicting records visible next to their evidence; empty means the source has no value, never a silent removal.
2. **Normalize freely; never change a value without explaining it.** Every changed value records the as-filed value, new value, reason, and evidence (`answers/assets/corrections.csv`, `upstream_errata.csv`, `table_corrections.csv`, `doubtful_numbers.csv`).
3. **Don't build on an inconsistent number.** Exclude inconsistent values from rates, totals, rankings, and site findings; label unverified anomalies `"Unusual, not proven wrong"`.

Apply **Kent Beck's Four Rules of Simple Design**, in order:

1. **Passes its checks** — deterministic, contract-valid, privacy-safe, and leak-free.
2. **Reveals intention** — readers grasp *what* a rule or transform does and *why* without chasing layers of indirection.
3. **No duplicated knowledge (DRY)** — every schema, suppression rule, wording table, and crosswalk lives in one authoritative home.
4. **Fewest elements (YAGNI)** — delete dead compatibility shims, unused flags, and speculative wrappers.

**Tidy first, in small reversible slices.** Separate structural cleanup (extracting a seam, splitting a god module) from behavioral changes whenever practical. Do not turn a targeted bug fix into a repo-wide rewrite.

---

## 2. 80/20 Dependency Injection (DI)

Good DI buys 80% of testability, offline reproducibility, and modularity with 20% of the ceremony. **Never introduce IoC containers, reflection-based wiring, service-locator globals, or single-implementation factory hierarchies.**

### Where to inject (the high-leverage 20%)

| Seam | Examples in `dad_data` | Why inject here |
| --- | --- | --- |
| **HTTP, R2 & publisher storage** | `httpx.Client` / `http_transport` (`publish.py:whole_answer`), R2 clients, `Protego` `robots.txt` fetchers | Enables offline replay, ETag-conflict simulation, and `403` refusal tests |
| **Subprocess & query engines** | `docspec` binary path, `duckdb` connection, `ddk` runner | Lets unit tests run fast against `tmp_path` fixtures without full builds |
| **Clocks, checksums & filesystem** | `now_fn`, `TMPDIR`, local snapshot roots, `output` / `--data` folders | Eliminates flaky wall-clock diffs and machine-local path coupling |
| **Data contracts & policy tables** | `corrections.csv`, `feeds.json`, ODCS contracts, `wording.json` | Keeps validation logic reusable across unit tests and production catalogs |

### Lightest idiom that fits

1. **Function / callback parameter (default for 1-verb seams):** pass `transport: Callable[...] = whole_answer` or `fetcher: Callable[[str], bytes]` rather than patching private helpers.
2. **Narrow `typing.Protocol` or TS interface (1–3 methods) for multi-verb collaborators:** favor structural typing (`R2Store`, `Clock`, `FeedFetcher`) so test fakes are 5–15 line objects.
3. **Functional core, imperative shell:** keep normalization, `k >= 11` suppression, discrepancy detection, and release diffing pure over immutable data (`@dataclass(frozen=True)` in Python; `readonly` types in TS). Push downloads, R2 writes, filesystem copies, and Express/Worker handlers to the outer shell.
4. **Avoid import-time side effects:** never perform HTTP calls, read `.env`/secrets, touch R2, or mutate globals when importing a module.
5. **No monkey-patching in production or new/touched tests:** Never mutate module globals, swap attributes on imported modules at runtime, or patch private internals (`monkeypatch.setattr` / `mock.patch`). Inject I/O, clocks, storage, and external SDKs via a 1-line callback or narrow `Protocol`/adapter parameter; when a third-party library offers no DI hook, wrap it in a thin 1-function boundary adapter. Scoped process-boundary harnesses (`monkeypatch.setenv`/`delenv`/`chdir`, `capsys`, or `vi.spyOn(console, ...)` in CLI/Worker tests) are permitted at composition roots; migrate legacy `monkeypatch.setattr` tests opportunistically when touching a seam rather than rewriting unrelated god-file callers.
6. **No hardcoded domain tables, duplicated copy, or artificial ceilings:** Derive jurisdiction crosswalks, agency/statute lists, regex tables, election-cycle ranges, and visitor copy from their single-source-of-truth contract, CSV/JSON catalog, or upstream parser (`RefSpec`, `spicy_docs_citations`, `wording.json`, `feeds.json`, `answers/assets/*.csv`)—never duplicate them in code or bake moving-target upper caps (e.g., `year <= 2026`). Named, single-owner **mathematical, statutory, privacy, and protocol constants** belong in code once at their enforcing boundary (e.g., `k >= 11`, OMB `80%`/`70%`, `180 MiB` shard cap, `XML_FORBIDDEN`, `ALLOWED_TELEMETRY_KEYS`, EAVS sentinels `-66/-77/-88/-99`, or explicit statutory geography guards required by [`DATA_GUIDELINES.md`](DATA_GUIDELINES.md)).

---

## 3. Fail-Closed Privacy, Compliance & Data Integrity

Every privacy and release boundary **fails closed**—missing config, unknown columns, or broken checks stop execution immediately.

- **Voter-level PII (`read.py`):** `PRIVATE` regex refuses voter-level PII columns unless human-reviewed under `"not_personal"` or constrained via `"only_values"`. Socrata queries require server-side `"group"`. `XML_FORBIDDEN` blocks DTD/XXE. `Protego` checks `robots.txt`, and `"by_hand": true` stops automated downloads—never bypass WAFs, CAPTCHAs, or `robots.txt`.
- **Two-ring private intake (`tools/r2_silver_intake/`):** enforce `pii_policy.py` (`PRIVATE_RESTRICTED_LICENSE`), fail-closed defaults, and `tools/r2_silver_intake/r2_silver_intake/cli/__init__.py:assert_no_private_leaks` before every R2 upload or receipt write.
- **Statistical disclosure control:** `tools/nc_mail_arrival/` (`K_SUPPRESSION_THRESHOLD = 11`) and `tools/voter_panel_partner_kit/` (`DEFAULT_MIN_CELL_K = 11`) enforce `k >= 11` 2D primary and complementary suppression (`ALL_SUPPRESSED` rollovers where needed), keeping true `0` distinct from suppressed `NULL`.
- **Edge allowlist & Worker secrets (`tools/wait_time_poller/`, `site/src/normalize.ts`):** project external feeds through a strict positive allowlist dropping editor/POC PII. `MANUAL_CANARY_TOKEN` fails closed (`503` if unconfigured, `401` on mismatch).
- **Graceful degradation on upstream `403`:** preserve prior verified partition rows with explicit warning annotations and retained refusal evidence so healthy sibling partitions still update. Never enable paid proxy/scraping routes without authorization.
- **Never default gates to `True`:** avoid `.get("passed", True)` or silent `except Exception: return []`. Distinguish *valid empty*, *suppressed*, *refused*, and *failed*.

---

## 4. Determinism, Contracts & Release Safety

- **Single-threaded determinism (`answers.py`):** keep `answers/limits.json` at `"compute_threads": 1` so aggregations run in fixed order and identical inputs produce byte-identical Parquet outputs.
- **Content-addressed builds & dead-rule refusal:** `answers.py:recipe()` hashes inputs and code before invoking DocSpec; the build refuses unused `table_corrections.csv` entries and broken rows.
- **Release guardrails (`publish.py`):** use `whole_answer` (avoids DDK's 8 MiB response truncation), SHA-256-bound `expected_changes.json` caps, `unchecked_survey` gating, ETag-guarded pointer swap, consumer readback verification, and `--restore` rollback.
- **Silver ODCS contracts (`tools/r2_silver_intake/`):** validate all 5 ODCS v3.2.0 contracts via `silver_odcs_gate.py` (DDK + DuckDB). `publish_silver_release.py` shards Parquet (`DEFAULT_SHARD_MAX_BYTES = 180 MiB`, staying below the 280 MiB ceiling) and fails closed on missing carried-forward objects.
- **No magic site copy:** visitor-facing table names, column descriptions, warnings, and publisher terms come from `wording.json`, `columns.json`, `plain_words.json`, and `publishers.json`—never omit warnings or hardcode rival text in React components.

---

## 5. DRY, DX & Cross-Boundary Seams

DRY governs **knowledge**, not incidental syntax. Deduplicate schemas, suppression policies, crosswalks, and contracts immediately; wait for the **Rule of Three** before extracting structural helpers with diverging callers.

- **Shared cross-boundary seams (edit with extra care):**
  - `site/src/normalize.ts` & `site/src/data/feeds.json` are imported directly by `tools/wait_time_poller/src/index.ts`. Changes must pass both `site/` and `tools/wait_time_poller/` checks.
  - `site/package.json` copies `corrections.csv`, `upstream_errata.csv`, `check_tests.csv`, and `state_files.csv` from `../answers/assets/` into `dist/data/`.
  - Shared SQL helpers live in `functions/` and shared column schemas live in `shared/`; reuse them before duplicating SQL expressions.
- **Actionable errors & predictable CLIs:** expected failures state **(1) what failed**, **(2) observed vs. expected**, and **(3) the concrete fix or next command**. Use exit codes `0` (success), `1` (domain/check failure), `2` (usage/environment error).
- **Zero-leak hygiene:** never commit home directory paths (use `$HOME/...` in docs, `Path.home()` in Python), tilde home shortcuts, private hostnames, tokens, or raw voter records.
- **License boundary:** root code and `site/` are `AGPL-3.0-only` (with MIT notice kept for `eavs_clc`-derived parts in `LICENSES/eavs_clc-MIT.txt`); compiled tables are CC BY 4.0 while upstream source terms remain in force.

---

## 6. LLMX (LLM Experience) Standards

Write code so both humans and fresh subagents can locate, verify, and edit safely in one pass:

1. **Module header (1–3 lines):** state responsibility, dependency/privacy tier (e.g., stdlib + PyArrow, zero R2 side effects), and main entrypoints.
2. **Explicit, grep-friendly naming:** use domain terms (`refuse_private`, `silver_odcs_gate`, `normalizeFeature`), avoid vague buckets (`utils.py`, `misc.ts`), and keep field names consistent across ODCS contracts, SQL columns, CLI flags, JSON APIs, and UI props.
3. **Complete boundary types:** Python uses `from __future__ import annotations`, PEP 604 unions (`X | None`), and typed dicts/dataclasses. TypeScript keeps `strict` typechecking clean (`tsc --noEmit`) with explicit `readonly` domain types—no casual `any`.
4. **Static discoverability:** avoid `from mod import *`, dynamic `setattr` wiring, or hidden global registries that defeat grep and AST checks.
5. **Executable guards over prose:** promote recurring review findings into Ruff rules, `pytest`/`tsx`/`vitest` checks, ODCS SQL rules, or CI workflows.

---

## 7. Refactoring, File Sizing & Module Structure

Keep modules small enough to read and review in a single pass.

### File-size budgets (signals, not blind caps)

| Category | Target / Rule | Action |
| --- | --- | --- |
| **New source modules** | **200–500 lines** (soft cap **~600**) | One cohesive domain or dependency seam per file |
| **Oversized god files (`> 1,000` lines)** | **No-growth ratchet** | Do not bolt new features onto god files; carve the touched seam into a sibling module first (*tidy first*) and keep a thin facade so callers stay intact |
| **Declarative exemptions** | Pragmatic | Do not artificially shard static catalogs, SQL lookup data, or `feeds.json` where splitting breaks locality |

**Active no-growth watch list:** Track live `> 1,000`-line hotspot LOC counts in each pod's [`docs/context/`](context/INDEX.md) brief (specifically `tools/r2_silver_intake/`, `site/src/server/` and `site/src/client/components/`, `tools/voter_panel_partner_kit/`, `tools/nc_mail_arrival/`, `tools/wait_time_poller/src/index.ts`, and `read.py`) rather than duplicating point-in-time LOC snapshots here.

### How to split (and when to consolidate)

- Split along **domain and effect seams** (types/schemas → pure transforms/validators → I/O/network → CLI/HTTP composition root)—never mechanical `_part1.py`/`_part2.py` slices.
- **Consolidate** duplicated policy, schemas, or pass-through wrappers immediately. **Inline and split** wrong abstractions that accumulate 3+ boolean mode flags for diverging callers.
- **Safe refactoring loop:** characterize baseline behavior → separate structural and behavioral commits → migrate callers and delete dead helpers (no half-migrated parallel code paths).

---

## 8. `eavs_clc` Upstream Parity & Native-DDK Migration Policy

Sibling repo `$HOME/Work/eavs_clc` (upstream `civictechdc/eavs_clc`, fork `mikewolfd/eavs_clc`) follows a **two-part mandate** (live remaining blockers and commit SHAs are tracked in [`docs/context/eavs-upstream.md`](context/eavs-upstream.md)):

1. **Keep `eavs_clc` minimal and upstream-clean:** anything remaining in `eavs_clc` must be a small, focused PR targeted to `civictechdc/eavs_clc` (no speculative fork-only frameworks).
2. **Migrate custom fork transforms natively into `dad_data`:** replace `pyproject.toml`'s pinned fork dependency by porting remaining `eavs` Python imports, asset lookups (`answers.py`), carried-over catalog tables, and `wait_times_ingest.py` references into native DDK/SQL/Python inside `dad_data`.

---

## 9. Language & Stack Quick Reference

| Stack | Location | Required Conventions |
| --- | --- | --- |
| **Python 3.12+** | Root, `functions/`, `scripts/`, `tools/*` | `uv` locked deps; Ruff `line-length = 100`, `force-sort-within-sections = true` (`r2_silver_intake` selects `E, F, I`); explicit `encoding="utf-8"`; narrow `except`; zero `print` leaks of PII or credentials. |
| **ODCS / SQL / DocSpec** | `sources/`, `shared/`, `answers/` | Reuse `shared/` columns and `functions/` helpers; short table on the left of joins; use `IS NOT DISTINCT FROM` uniformly when joining nullable keys; validate with `ddk check` and `docspec`. |
| **TypeScript / React 19 / Vite 8 / Express 5 / Tailwind v4** | `site/` | Bun lockfile (`bun install --frozen-lockfile`); `hyparquet` Parquet reading; keep `src/static/build.ts` static output in strict parity with Express server routes; keep `normalize.ts` edge-safe (no Node-only APIs). |
| **Cloudflare Workers / Vitest** | `tools/wait_time_poller/` | `npm ci`, `tsc --noEmit`, `vitest run`; keep Worker handlers free of Node-only globals; verify `check:deploy` before deploy; fail closed on missing secrets. |

---

## 10. Pre-Merge Self-Check

- [ ] **3-Rule Integrity & Privacy:** As-filed values stay visible, changes carry reasons/evidence, inconsistent numbers stay out of rates/totals, and PII/disclosure/`robots.txt` gates fail closed.
- [ ] **80/20 DI, Data-Driven Rules & Determinism:** External I/O, storage, and clocks are injected (no global mutation or `monkeypatch.setattr` on private internals); domain lists, year ceilings, and visitor copy come from contracts/catalogs rather than duplicated constants (keeping single-owner statutory/protocol invariants at their enforcing boundary); `compute_threads: 1` determinism holds; shared seams (`normalize.ts`, `feeds.json`, `answers/assets/`) are checked across consumers.
- [ ] **Structure & Ratchet:** New modules stay within ~200–500 lines, god files did not grow, and `eavs_clc` changes honor the upstream-PR vs. native-DDK rule.
- [ ] **Checks & Hygiene:** All relevant commands in [`docs/TEST_PLANNING.md`](TEST_PLANNING.md) pass with exact counts and zero leaks.
