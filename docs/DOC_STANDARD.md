# Documentation Standard (`dad_data`)

Writing, structure, and shared-context documentation standards for human contributors, co-code actors, and AI coding agents in `dad_data`.

> **Core Thesis:** Documentation exists to **speed up user understanding and safe contributor changes**, not to narrate code line by line. Keep one authoritative home per fact (DRY), put conclusions first (60-second scan), keep shared context briefs short and anchored to live commits (LLMX), and never hide caveats or data limitations.

---

## 1. Core Principles (XP, DRY, DX & LLMX)

1. **Optimize for the reader's next action.** Open every document with 1–3 sentences stating *who* it serves, *what* task or decision it unlocks, and *where* to go for deeper detail.
2. **One source of truth per fact (DRY).** Never copy-paste contract schemas, wording tables, CLI matrices, or suppression rules across docs. Link to the canonical source (`README.md`, `AGENTS.md`, `wording.json`, `columns.json`, `sources/*.json`, or `tools/r2_silver_intake/r2_silver_intake/intake/contracts/*.odcs.json`).
3. **Update docs in the same slice as code.** Any change to a contract, privacy gate, verification command, shared seam, or `eavs_clc` migration step is incomplete until its matching doc and `docs/context/<area>.md` brief reflect live HEAD.
4. **Separate durable design from run receipts.** Keep architecture rules, mental models, and invariants timeless; put timestamps, planted-error counts (`answers/assets/check_tests.csv`), and state-file comparisons (`answers/assets/state_files.csv`) in dedicated evidence files.
5. **Write for humans and fresh subagents (LLMX).** Short bounded files, predictable headings, verified `path:symbol` anchors, and explicit tradeoffs let a new actor orient in one read instead of grepping the whole repo.

---

## 2. The Five Documentation Tiers

Place every piece of documentation in its single matching tier:

| Tier | Canonical Location | Purpose & Audience | Size & Freshness Rule |
| --- | --- | --- | --- |
| **1. Onboarding & Package READMEs** | `README.md`, `tools/*/README.md`, `site/design/` | Contributors & external readers: mission, 3-Rule Mandate, setup, quickstart, limits | Concise; commands match CI and current tree |
| **2. Shared Actor Context** | `docs/context/INDEX.md`, `docs/context/TRADEOFFS.md`, `docs/context/SWARM_MISSION.md`, `docs/context/<area>.md` | Co-code actors & fresh subagents: 60-second mental models, anchors, invariants, DI seams, tradeoffs, roster charter, refactor backlog | `INDEX.md <= 80`L; `SWARM_MISSION.md <= 180`L; `TRADEOFFS.md` & each brief **<= 250 lines** (pruned every pass) |
| **3. Governance & Pinned Guides** | `AGENTS.md`, `CLAUDE.md`, `docs/CODE_STYLE.md`, `docs/TEST_PLANNING.md`, `docs/DOC_STANDARD.md`, `docs/DATA_GUIDELINES.md`, `docs/DESIGN_GUIDELINES.md` | All contributors & agents: engineering rules, privacy gates, test tiers, doc rules, data & insights standards, design/IA/editorial rules | Guides **<= 220 lines**; `AGENTS.md` **<= 200**; `CLAUDE.md` **<= 60** |
| **4. Catalog & Data Contracts** | `sources/`, `shared/`, `answers/contracts/`, `wording.json`, `columns.json`, `plain_words.json`, `publishers.json` | Machine-executed ODCS docs & visitor-facing website copy | Single source of truth; site reads directly from catalog |
| **5. Evidence & Audits** | `answers/assets/check_tests.csv`, `state_files.csv`, `doubtful_numbers.csv`, `corrections.csv`, `upstream_errata.csv` | Verifiable audit trail for every changed, inconsistent, or unusual number | Commit SHAs, basis (`contradiction` vs. `judgment`), source URLs |

---

## 3. Shared Actor Context Briefs (`docs/context/`)

Files under `docs/context/` give contributors and freshly spawned subagents **60-second domain mastery** before touching code. Enforce them mechanically via:

```bash
python3 -S -B .agents/skills/dad-data-expert-refactor-swarm/scripts/audit_context_briefs.py --repo-root "$PWD"
```

### Required header & caps for every `docs/context/<area>.md`

- **Line budget:** **<= 250 lines** total (prune stale entries or split along domain seams when approaching the cap).
- **Header metadata:** every brief MUST include `Last verified commit:` (short SHA + date matching live verification, enforced mechanically by `audit_context_briefs.py`); domain pod briefs also include `Owned paths:`, `Expert pod:`, and `Related briefs:` (specialist briefs use `Owner:` and `Scope:`).
- **Mental model cap:** `## Mental Model` must stay **<= 15 lines** (prose/bullets describing flow across core entrypoints—no pasted code dumps that rot).

### Six required headings (exact wording enforced by `audit_context_briefs.py`)

Every `docs/context/<area>.md` brief MUST use these exact six `##` headings in order:

1. `## Mental Model` — `<= 15` lines tracing data/request flow across entrypoints.
2. `## Architecture & Key Anchors` — verified file paths, key symbols, LOC on oversized files, and cross-boundary dependencies.
3. `## Invariants & Gotchas` — fail-closed privacy rules, disclosure controls, `403` degradation, determinism rules, and silent traps with exact `file:symbol` pointers.
4. `## DI Seams & Test Surface` — 80/20 injection seams, fakes, and the fastest exact test commands covering this area.
5. `## Prior Decisions & Tradeoffs` — concise table (`Decision | Chosen approach | Rejected alternatives & why | Anchor / evidence`) preventing repeat dead ends.
6. `## Refactor Backlog` — prioritized XP refactoring targets (god-file seam splits, duplicated policy, missing DI, `eavs_clc` migration items). Delete items once fixed and verified.

### Index and cross-cutting tradeoffs

- **`docs/context/INDEX.md`:** concise routing table (`<= 80` lines) mapping each directory/surface to its `docs/context/<area>.md` brief, owning pod, and fastest check command.
- **`docs/context/TRADEOFFS.md` (`<= 250` lines):** cross-cutting architectural tradeoffs (single-threaded determinism vs. speed, static vs. Express site parity, `k >= 11` disclosure vs. granularity, native-DDK migration vs. upstream `eavs_clc` PRs).
- **`docs/context/SWARM_MISSION.md` (`<= 180` lines):** 16-worker roster charter, disjoint ownership boundaries, wave loop, scoring rubric, and safety boundaries.

---

## 4. Honesty, Precision & Visitor-Copy Rules

1. **Preserve uncertainty labels.** Clearly distinguish *verified contradiction* (`basis=contradiction`), *editorial judgment* (`basis=judgment`), *unusual, not proven wrong*, and *planned/unverified*. Never present unverified anomalies as proven errors.
2. **Never omit warnings or source provenance.** Visitor-facing descriptions belong in `wording.json`, `columns.json`, `plain_words.json`, and `publishers.json`. Every outside source needs name, URL/reference, and license/terms respected. Because `publish.py:add_sources` moves contract `description.limitations` to `technicalNotes` and takes site cautions from `wording.json`, update `wording.json`'s `limitations` and `publishers` in the same commit as any contract caveat change or new upstream join. Also check each column newly joined to a full-panel mart against `answers/contracts/numbers_by_state.json`.
3. **Verify every code anchor before writing it.** Check that every cited file path, symbol name, CLI flag, line count, workflow job, and commit SHA exists in the current tree (`HEAD`). Never guess a path or symbol.
4. **Record check-test history honestly.** Add a row to `answers/assets/check_tests.csv` only for checks merged on `main`, never speculative branches.
5. **Plain language over jargon.** Especially in `wording.json`, `plain_words.json`, and PR summaries, explain user/visitor impact in 1–2 plain, jargon-free sentences.

---

## 5. Prose Craft, Formatting & Zero-Leak Hygiene

- **Lead with the rule:** conclusion first, minimal supporting condition or example second.
- **Active voice & tight paragraphs:** prefer `"Refuse unreviewed PII columns in read.py"` over passive phrasing; keep paragraphs `<= 5` lines and sentences crisp.
- **Exact identifier fidelity:** match column names, contract keys, CLI flags, env vars, and file paths verbatim between code and docs.
- **Tables for comparisons:** use concise Markdown tables for tiers, tradeoffs, ownership, and verification matrices.
- **Zero-leak hygiene:** never write literal local home paths (use `$HOME/...` in docs and `Path.home()` in Python), tilde home shortcuts, private hostnames, bucket secrets, API tokens, or real voter records.
- **Blind-review governance docs and skills with matching skills:** Whenever creating or substantively revising `AGENTS.md`, `CLAUDE.md`, any pinned guide (`docs/CODE_STYLE.md`, `docs/TEST_PLANNING.md`, `docs/DOC_STANDARD.md`, `docs/DATA_GUIDELINES.md`, `docs/DESIGN_GUIDELINES.md`), or any agent skill (`SKILL.md`), run an independent read-only blind review using the matching skills (`skill-authorship`, `robust-code`, `clear-writing`, `frontend-design`, `web-design-guidelines`, `civic-election-data-architect`) before landing.
- **Working links:** use relative Markdown links inside the repo and confirm every target file and heading anchor exists.

---

## 6. Pre-Merge Documentation Self-Check

- [ ] **Right tier & DRY:** Does every fact live in its single canonical doc rather than duplicating another file?
- [ ] **Context brief compliance:** Do touched `docs/context/<area>.md` files have `Last verified commit:`, `<= 250` lines, `## Mental Model` `<= 15` lines, and all 6 exact headings?
- [ ] **Audit green:** Does `audit_context_briefs.py` pass without errors?
- [ ] **Honest scope & visitor warnings:** Are caveats, `basis` labels, unverified checks, and upstream terms accurately preserved?
- [ ] **Verified anchors & zero leaks:** Do all paths, symbols, links, and commands resolve with zero leaked home paths, hostnames, or secrets?
