# Test Planning Guide (`dad_data`)

XP-inspired, risk-proportional test planning and verification standards for `dad_data`.

> **Core Thesis:** Tests exist to prove **data integrity, privacy safety, deterministic builds, and visitor trust**—not to chase coverage percentages. Plan tests *before* coding, push 80%+ of checks into fast deterministic Tier 1 unit/DI-fake tests, pair every validator or suppression gate with a **planted negative control**, and report exact receipts honestly.

---

## 1. XP Test Planning Principles

1. **Test-first (red → green → tidy).** State the user- or visitor-visible contract, the worst silent failure mode, and the cheapest test that catches it before editing code. Reproduce every bug in a failing test *first*.
2. **Assert behavior and integrity invariants, not mock trivia.** Test Parquet outputs, SQL quality rules, HTTP status codes, rendered visitor text, and suppression properties so safe refactors stay green.
3. **Follow the 80/20 test pyramid with explicit DI (no monkey-patching internals):** push most logic, privacy, error, and recovery checks into fast pure Python `pytest` and TS `tsx`/`vitest` suites using injected fakes, callbacks, and `tmp_path`. Never mutate module globals or use `monkeypatch.setattr` / `mock.patch` on private internals in new or touched tests—add a narrow DI parameter or 1-function boundary adapter instead (scoped process-boundary harnesses like `monkeypatch.setenv`/`delenv`/`chdir`, `capsys`, or `vi.spyOn(console, ...)` remain allowed at composition roots; see [`CODE_STYLE.md#2-8020-dependency-injection-di`](CODE_STYLE.md#2-8020-dependency-injection-di)). Reserve full DocSpec builds, Playwright E2E, and release rehearsals for integration and boundary verification.
4. **Never fake green.** Do not widen thresholds, drop failing assertions, silence `checked_answers.csv` warnings, or weaken suppression checks to force CI green.

---

## 2. The Five Verification Tiers

Pick the lowest tier that can genuinely falsify each risk; combine tiers when a change crosses boundaries (for example, changing `site/src/normalize.ts` requires Tiers 1 and 4 across both `site/` and `tools/wait_time_poller/`).

| Tier | What it proves | Speed & Runner | Canonical Scope |
| --- | --- | --- | --- |
| **Tier 1: Pure Unit & DI Fakes** | Parsing, normalization, PII regexes, `k >= 11` suppression math, `whole_answer`/ETag logic, `normalize.ts` allowlist, React helpers, error paths | `ms–s`; offline (`pytest`, `tsx --test`, `vitest run`) | `tests/`, `tools/*/tests/`, `site/src/**/*.test.ts*`, `tools/wait_time_poller/test/` |
| **Tier 2: Contract, DocSpec & ODCS SQL** | Contract schema conformance, `shared/`/`functions/` correctness, Ruff lint/format, `tsc --noEmit`, 5 Silver ODCS v3.2.0 rules via DDK/DuckDB | `s`; `ruff`, `tsc`, `ddk check`, `docspec test-functions`, `EAVS_REQUIRE_DDK_QUALITY=1` | `.github/workflows/check.yml`, `tools.yml`, `silver_odcs_gate.py` |
| **Tier 3: Integration & Pipeline Determinism** | End-to-end public answer build, unused `table_corrections.csv` detection, survey cross-checks, `run_check_tests.py` planted-error detection | `min`; `answers.py --allow-missing`, `survey.yml` rule suite, `scripts/run_check_tests.py` | `.github/workflows/check.yml`, `survey.yml` |
| **Tier 4: Browser E2E & Static Parity (`site/`)** | Express server routes, static HTML/data build (`build:static`), Playwright browser flows, static smoke tests, warning/errata visibility | `1–3 min`; `test:e2e`, `test:static`, `test:e2e:static`, `test:smoke:static` | `.github/workflows/site.yml`, `site/e2e/` |
| **Tier 5: Release Rehearsal, R2 & `eavs_clc` Parity** | Full `publish.py` rehearsal (`out/rehearsal`), pointer-swap readback, `--restore`, Silver shard/carry-forward checks, `eavs_clc` upstream parity | `min–tens of min`; local/authorized creds only | `publish.py`, `publish_silver_release.py`, `$HOME/Work/eavs_clc` |

---

## 3. Lightweight 5-Point Test Plan Template

Skip formal plans for typo fixes. For any feature, contract, privacy rule, refactor, or bug fix touching state/I/O, sketch this 5-point plan *before* implementing:

```markdown
### Test Plan: <short user-visible change>
1. **User / visitor contract:** <observable table, page, warning, or exit code that must hold>
2. **Critical failure modes:** <2–4 worst silent bugs: PII leak, k < 11 recovery, silent drop of inconsistent value, stale correction, broken static route>
3. **80/20 DI seams:** <what uses fakes/tmp_path/local HTTP vs. real DocSpec, DuckDB, Playwright, or R2>
4. **Planned checks by tier:**
   - Tier 1: <happy paths + edge boundaries + planted negative controls>
   - Tier 2/3: <ruff, tsc, ddk check, docspec test-functions, answers.py --allow-missing>
   - Tier 4/5 (if site/publish/eavs_clc): <E2E/static parity, rehearsal, upstream parity>
5. **Explicit non-coverage:** <what these checks do NOT prove and what follow-up verifies it>
```

### Sizing guide

- **Small bug fix:** 1 failing Tier 1 reproduction test → fix → package test suite + linter/typecheck.
- **New source or contract rule:** Tier 1 edge cases + Tier 2 `ddk check` / `docspec test-functions` + Tier 3 `answers.py --allow-missing`.
- **Privacy, suppression, or Worker change:** Full 5-point plan + mandatory planted negative controls (PII leakage, `k < 11` complement recovery, missing secret `503`/`401`, `403` partition preservation).
- **Site UI or `normalize.ts` / `feeds.json` / `answers/assets/` change:** Tiers 1–4 for `site/` **and** `tools/wait_time_poller/` when touching shared files.
- **Publish or `eavs_clc` migration change:** Full 5-point plan through Tier 5 rehearsal and parity diff against prior release or upstream output.

---

## 4. Planted Negative Controls & Anti-Vacuity Rules

Every guard, validator, quality rule, or suppression engine is incomplete until a **planted bad input proves it fails closed**:

| Boundary | Required planted negative control |
| --- | --- |
| **PII & `read.py` safety** | Unreviewed voter-level column (`birth_date`, `last_name`, `voter_id`), Socrata query missing `"group"`, XML with `<!DOCTYPE`/`<!ENTITY>`, blocked `robots.txt` or `"by_hand": true`, private-enclave leak caught by `assert_no_private_leaks` |
| **Inconsistent-number suppression** | Conflicting survey value excluded from rates/totals yet visible as filed in `survey_inconsistent_numbers` and on the place page; `scripts/run_check_tests.py` plants synthetic survey errors and verifies checks catch them |
| **`k < 11` disclosure control** | Single-row or 2D marginal subtraction cell `< 11` triggers primary + complementary suppression (and `ALL_SUPPRESSED` rollover where strata sum `< 11`); true `0` remains distinct from suppressed `NULL` |
| **Stale / unused corrections** | Unused row in `table_corrections.csv`, hash mismatch, or stale `checked_answers.csv` fragment stops the build; changed live table without `expected_changes.json` SHA-256 entry stops `publish.py` |
| **Broken links, assets & secrets** | Missing `answers/assets/*.csv` copy, broken static route/link, missing `MANUAL_CANARY_TOKEN` (`503`) or bad bearer token (`401`), missing carried-forward R2 object in `publish_silver_release.py` |
| **Upstream `403` degradation** | Simulated `403` on one partition preserves prior verified rows with explicit warning annotations and refusal evidence while healthy sibling partitions still update |

**Guard against vacuous passes:** assert that checks actually inspected rows (`checked > 0`, `failed_rule_count == 0`, non-empty expected outputs) and match specific error diagnostics (`pytest.raises(..., match=...)`, `assert.rejects(...)`) rather than broad exception catches.

---

## 5. Zero Dark Tests, Determinism & Test Hygiene

- **Zero dark tests:** every new test file must be discovered by CI—root `tests/test_*.py` (`testpaths = ["tests"]`), `tools/*/tests/`, `tools/wait_time_poller/test/` (`vitest run`), and **`site/` tests explicitly listed in `site/package.json` scripts** (`test:unit`, `test:live`, `test:static`, `e2e/`). Do not leave orphaned `*.test.ts*` files unlisted in `site/package.json`.
- **Deterministic, DI-clean & isolated:** no live network calls in Tier 1 tests; inject fake clocks, fetchers, paths, and data tables via explicit parameters instead of `sleep(...)` or patching module globals/private internals (keeping `setenv`/`delenv`/`chdir` or `capsys` strictly at CLI/Worker composition roots); use `tmp_path` / temp dirs; never read or mutate `$HOME` or real R2 buckets. On macOS, pass `TMPDIR=/private/tmp` when path validators reject `/tmp` symlinks (notably `tools/survey_error_evidence`).
- **Keep test code readable (DX/LLMX):** Arrange → Act → Assert; prefer small local factory helpers over deep fixture chains; parametrize boundary matrices (`0`, `1`, `10`, `11`, `12`, empty, UTF-8, `NULL`, `NaN`).
- **Byte-identical builds:** verify `answers.py` runs with `compute_threads: 1` (`answers/limits.json`); treat unexpected SHA-256 diffs across unchanged inputs as bugs, not noise.

---

## 6. Exact Verification Commands (CI Parity)

Run from the repository root unless noted (mirrors `.github/workflows/{check,site,survey,tools}.yml`):

### Root Python, contracts & answers (`check.yml`, `survey.yml`)

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest
# Run docspec-backed DataFusion parity tests (skipped above when docspec is not on PATH):
PATH="$HOME/.cargo/bin:$PATH" uv run pytest -rs tests/test_answers.py tests/test_known_errors.py tests/test_survey_oom_parity.py
uv run ddk check project.ddk.json
uv run ddk check answers.ddk.json
uv run docspec --limits limits.json test-functions --catalog functions
uv run python answers.py --allow-missing
# Rehearsal publish (dry rollback; writes out/rehearsal, changes nothing live)
uv run python publish.py
# The site's live tests on that rehearsal, before anyone sees the release
npm --prefix site run test:release
```

Note: `survey.yml` runs `ddk run project.ddk.json survey_places ... survey_errata --output out --docspec "$HOME/.cargo/bin/docspec" --limits limits.json` weekly and on survey PRs.

### WB-014 Cross-File Full-Suite & DataFusion Engine-Limit Gate

Before merging edits to shared SQL (`sources/survey_*.sql`, `answers/tables/*.sql`, `functions/`), `answers.py`, or `k >= 11` privacy gates, single-file runs are insufficient—run **both** the full cross-file `uv run pytest` suite and real `docspec` DataFusion parity/memory-limit checks (enforcing `answers/limits.json`, `compute_threads: 1`):

```bash
uv run pytest
PATH="$HOME/.cargo/bin:$PATH" uv run pytest -rs tests/test_answers.py tests/test_known_errors.py tests/test_survey_oom_parity.py
uv run docspec --limits limits.json test-functions --catalog functions
```

For `k >= 11` privacy-gate edits under `tools/`, also run the full tool suite (`EAVS_REQUIRE_DDK_QUALITY=1 uv run --locked pytest` in `tools/r2_silver_intake`, plus `tools/nc_mail_arrival` and `tools/voter_panel_partner_kit` when touched). Never merge if `docspec`-backed DataFusion checks were silently skipped.

### Dad Site (`site/`, `site.yml`)

```bash
cd site && bun install --frozen-lockfile
npm run typecheck && npm test
npm run build
(NODE_ENV=production node dist/server.js & SERVER_PID=$!; trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT; npm run test:e2e)
SITE_URL=https://vote.civictechdc.org npm run build:static && npm run test:static
(./node_modules/.bin/tsx src/static/serve.ts & SERVER_PID=$!; trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT; npm run test:e2e:static && npm run test:smoke:static)
```

### Tools (`tools/`, `tools.yml`)

```bash
# wait_time_poller
(cd tools/wait_time_poller && npm ci && npm run typecheck && npm test)
# voter_panel_partner_kit
(cd tools/voter_panel_partner_kit && uv run --locked pytest)
# survey_error_evidence (TMPDIR=/private/tmp avoids macOS /tmp symlink rejection)
(cd tools/survey_error_evidence && TMPDIR=/private/tmp uv run --locked pytest)
# nc_mail_arrival
(cd tools/nc_mail_arrival && uv run --locked pytest)
# r2_silver_intake (requires poppler-utils, tesseract-ocr, qpdf, unzip, duckdb + spatial ext)
(cd tools/r2_silver_intake && uv run --locked ruff check . && uv run --locked ruff format --check . \
  && EAVS_REQUIRE_DDK_QUALITY=1 uv run --locked pytest)
```

### Governance & Context Brief Audit

```bash
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"
python3 -S -B -m unittest discover -s .agents/skills/dad-data-expert-refactor-swarm/scripts -p 'test_*.py' -v
```

---

## 7. Honest Verification Reporting

Every PR summary, ticket note, or agent handoff must report:

1. **Exact commands executed** (plus any relevant env vars like `TMPDIR=/private/tmp`, `EAVS_REQUIRE_DDK_QUALITY=1`, or `SITE_URL`).
2. **Exact counts** (`N passed`, `M skipped` with reason, `0 failed`).
3. **Explicit unverified scope** (e.g., `"Unit + static build verified; live R2 publish rehearsal, Playwright E2E, and survey.yml full run not executed"`).

Never summarize a single-file run as `"tests pass"`, and never cite `answers/assets/check_tests.csv` results for checks not yet merged to `main`.
