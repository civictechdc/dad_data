# CLAUDE.md — `dad_data`

Read and follow these pinned governance files before planning, editing, or reviewing code:

- @docs/CODE_STYLE.md
- @docs/TEST_PLANNING.md
- @docs/DOC_STANDARD.md
- @docs/DATA_GUIDELINES.md
- @docs/DESIGN_GUIDELINES.md
- [AGENTS.md](AGENTS.md) — repository layout, safety/privacy invariants, `eavs_clc` parity mandate, 7-pod ownership, and CI verification commands.
- [docs/context/INDEX.md](docs/context/INDEX.md) — routing table to domain briefs (`docs/context/<area>.md`) and cross-cutting tradeoffs (`docs/context/TRADEOFFS.md`).

Quick reminders:

1. Obey the **3-Rule Data Integrity Mandate** in [README.md](README.md): show what was filed, never change a value without explaining it, and never build on an inconsistent number.
2. Fail closed on PII, `k >= 11` disclosure control, `robots.txt` / `by_hand: true`, `MANUAL_CANARY_TOKEN`, and release guards; preserve prior verified rows on upstream `403`.
3. Never grow `> 1,000`-line god files, never leak home paths or secrets (use `$HOME/...` in docs, `Path.home()` in Python), and verify every touched consumer across shared seams (`site/src/normalize.ts`, `site/src/data/feeds.json`, `answers/assets/`).
4. Keep `$HOME/Work/eavs_clc` minimal and upstream-PR-clean; migrate custom transforms natively into DDK `dad_data`.
