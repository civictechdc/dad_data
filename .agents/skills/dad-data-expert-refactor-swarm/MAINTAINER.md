# Maintainer Notes: `dad-data-expert-refactor-swarm`

Kept outside runtime `SKILL.md` loading per `skill-authorship`.

- **Single sources of truth:** Coding/DI rules live in `docs/CODE_STYLE.md`, testing/CI parity in `docs/TEST_PLANNING.md`, documentation rules in `docs/DOC_STANDARD.md`, data/integrity/insights rules in `docs/DATA_GUIDELINES.md`, design/IA/accessibility rules in `docs/DESIGN_GUIDELINES.md`, cross-site Council personas in the global `civic-data-design-council` skill, and the 16-worker roster/loop/scoring charter in `docs/context/SWARM_MISSION.md`.
- **Enforceable vs. prose boundaries:** `scripts/audit_context_briefs.py` mechanically checks guide/brief caps, headings, links, anchors, and home-path leaks (and runs in `.github/workflows/check.yml`). Runtime prose cannot enforce tool-level read-only isolation on write-capable `share`/`inherit` workers; describe those workers as *policy read-only*.
- **Mandatory blind review on changes:** Substantive changes to `SKILL.md`, `SWARM_MISSION.md`, or any of the 5 pinned guides MUST pass an independent read-only blind review using matching skills (`skill-authorship`, `robust-code`, `clear-writing`, `frontend-design`, `web-design-guidelines`, `civic-election-data-architect`) before landing.
- **Evidence limits:** Passing `audit_context_briefs.py` proves structural, link, anchor, and leak compliance only—never runtime correctness, statistical accuracy, or visual UI fidelity.
