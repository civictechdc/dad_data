# Design, Information Architecture & Editorial Guidelines (`dad_data`)

Standards governing how `vote.civictechdc.org` (`site/`) presents election data, missingness, warnings, and interactive comparisons so residents understand what affects them in seconds while journalists and researchers can audit every source.

Use this guide alongside [`CODE_STYLE.md`](CODE_STYLE.md), [`TEST_PLANNING.md`](TEST_PLANNING.md), [`DOC_STANDARD.md`](DOC_STANDARD.md), and [`DATA_GUIDELINES.md`](DATA_GUIDELINES.md). Visual tokens, page layouts, vocabulary, and accessibility baselines live in [`site/design/design-system/README.md`](../site/design/design-system/README.md), [`structure.md`](../site/design/design-system/structure.md), [`voice.md`](../site/design/design-system/voice.md), [`tokens.css`](../site/design/design-system/tokens.css), [`tokens.json`](../site/design/design-system/tokens.json), and [`accessibility-audit.md`](../site/design/accessibility-audit.md)—compose them rather than duplicating tokens here.

> **Core Thesis:** Answer the reader's plain-English question first, obey the **3-Rule Data Integrity Mandate** ([`README.md`](../README.md#show-the-data-and-show-where-it-is-inconsistent)), keep uncertainty and provenance unmistakable within the site's calm `Paper / Ink / Blue / Orange` system, and never build cockpit clutter or opaque composite scores.

---

## 1. Information Architecture & Anti-Sprawl Discipline

1. **Four linked objects, zero dead ends:** Organize every page around `Finding`, `Question`, `Place`, and `Measure` ([`structure.md`](../site/design/design-system/structure.md)) so visitors walk sideways from a local county to its laws, measures, and sources without bouncing back to menus.
2. **Fold before adding new surfaces:** Never add a top-level menu item or standalone page when a dataset belongs inside an existing topic/place page, an existing sister site (`ddk.spicygov.ai`, `spicygov.ai`, `congress.spicygov.ai`), or invisible `L2` denominator/entity infrastructure.
3. **Progressive disclosure using one consistent control:**
   - **Default view:** Plain-English headline answer, numbers people can picture, peer comparison, and `"What don't we know?"` caveat box.
   - **Inline evidence (`Show the numbers / Hide the numbers`):** Keep the single locked disclosure control ([`voice.md`](../site/design/design-system/voice.md), [`ShowNumbers`](../site/design/design-system/components/ShowNumbers/README.md)) for exact rates, margins of error, sources, and API/download links—never invent competing labels like `"Show the data"`.
   - **Deep exploration:** Route full-table inspection and downloads to `/data/:alias` and `/explore` without leaking raw internal parser flags, hashes, or machine keys into default prose or URLs.
4. **Honest sister-site links:** Link sister sites using verified live URLs with a clear external cue (`↗`), naming the exact question the sister site answers.

---

## 2. Plain-English Content, Voice & Editorial Safety

Follow all nine rules, the locked labels, and the canonical word list in [`voice.md`](../site/design/design-system/voice.md) (especially Rules 5–7: describe what happened with `"after"`/`"where"` not `"caused"`, use neutral verbs with named comparators, and talk about offices and rules rather than motives). Enforce four additional editorial rules:

1. **Calm baseline, honest exceptions:** Never plaster green "verified" badges or stacked warning pills over healthy rows. Reserve warning/anomaly cues for genuine exceptions, inconsistent records, or low coverage (aligned with OMB No. 2 `80%` unit / `70%` item and MIT EPI `85%` + large-jurisdiction thresholds in [`DATA_GUIDELINES.md`](DATA_GUIDELINES.md)), without dropping mandatory `"What don't we know?"`, `"Checks agree"`, or peer `StatusChip`s.
2. **Keep `Inconsistent`, `Changed`, and `Unusual` strictly distinct:** Match [`site/src/inconsistent.ts`](../site/src/inconsistent.ts) and [`Inconsistent.tsx`](../site/src/client/components/Inconsistent.tsx):
   - **`Inconsistent`** (`--orange-soft` / `--orange-deep`): proven contradiction excluded from rates and rankings yet kept visible as filed.
   - **Explained corrections (`ChangedBox` + `/how-we-know#errata`):** show as-filed value, used/compared value, reason, and source link (`ChangedBox`), with `basis` (`contradiction` vs. `judgment`) surfaced in the errata table.
   - **`Unusual, not proven wrong`** (`border-dashed` `--ink-muted`): unverified anomaly—never label it *"wrong"*, *"fraud"*, or insider jargon like *"Lead"*, and link directly to primary records instead of offering a fact-citation copy button.
3. **Zero composite "corruption" or "friction" scores:** Never collapse distinct institutional metrics, missingness, or third-party scorecards into a single opaque grade or index. Display each measure with its denominator, coverage share, and methodology side-by-side.
4. **Plain-English scope lines for sensitive legal & domain records:**
   - **Enacted law names:** Lead with the human law name followed by the code pin (`Help America Vote Act, § 301 (52 U.S.C. § 21081)`), never upgrade proposed bills to enacted law, and never auto-expand ambiguous English-word acronyms (`VOTE`, `HELP`, `SAFE`).
   - **`.gov` domain hygiene:** Frame strictly as *verified CISA `.gov` domain registration*, noting shared county domains and never calling absence an *"unsecured office"* or *"cybersecurity score."*

---

## 3. Visual Systems, Charts & WCAG 2.1 AA Accessibility

1. **Preserve the site's visual signature:** Build strictly from [`tokens.css`](../site/design/design-system/tokens.css) and [`tokens.json`](../site/design/design-system/tokens.json) (`--paper` / `--ink` / `--night` dark bands, `--orange` for local high points, `--blue` for wider peer bands; heed `tokens.json` contrast limits such as never placing `--orange` text on `--paper-sunk`).
2. **Color & icon restraint (hard rules from [`design-system/README.md`](../site/design/design-system/README.md)):**
   - **Never use red/green for meaning:** `--live` green appears *exclusively* as the live dot on election-day wait times.
   - **Do not add an icon set:** Words, border patterns (solid vs. dashed), and `↑`/`↓` do the work; mark decorative glyphs (`#`, `↑`, `↓`, `→`) with `aria-hidden="true"`.
   - **Never use partisan red/blue palettes** for non-party comparisons.
3. **Honest, distortion-free charts:** Anchor bar baselines at `0`; render `Does not apply` (`-88`) and `Not available` (`-99`) explicitly (never as `0`); keep small-N uncertainty and peer medians visible; cap simultaneous trajectories and paginate/group lists `> 10` rows using `SortableTable`'s `"Show all N"` / `"Show only K"` pattern or domain filters.
4. **Non-negotiable WCAG 2.1 AA baseline ([`accessibility-audit.md`](../site/design/accessibility-audit.md)):**
   - **Contrast & typography:** `>= 4.5:1` text, `>= 3.0:1` graphics and form-field borders (`--ink`/`--ink-muted`, never `--line`), `12px` minimum font size, `75ch` max reading width.
   - **Keyboard & focus:** Single `<h1>` + `<main id="main-content">` with `Skip to main content` link (`scroll-margin-top`), visible `:focus-visible` double ring on both light `--paper` and dark `--night` (never bare `outline: none`), full ARIA `tablist`/`tabpanel` keyboard navigation (distinct from `aria-pressed` toggles), `aria-live="polite"` / `role="alert"` for async status/errors, and mandatory **`prefers-reduced-motion: reduce`** handling.
   - **Chart, map & table parity:** Every chart exposes a captioned data table under `"Show the numbers"` (never gesture-only hover/scrub without keyboard and table equivalents); every map exposes spoken state links + `"Show as a list"`; tables include `<caption>`, `<th scope="col|row">`, `aria-sort`, and focusable named scroll containers (`tabindex="0" role="region" aria-label`).

---

## 4. Mobile-First Ergonomics (`320px` Reflow / `390px` Floor) & Parity

- **Responsive reflow:** Every page, card grid (`minmax(min(Npx, 100%), 1fr)`), and chart MUST reflow cleanly down to **`320px`** (WCAG 1.4.10 400% zoom) and feel effortless on **`390px`** phones with zero horizontal page overflow.
- **Touch targets:** Enforce **`>= 44px × 44px`** interactive tap areas (`min-w-11 min-h-11`) on links, filters, tabs, disclosures, and controls—never stack zero-gap tiny inline links.
- **Mobile charts & drawers:** Show active chart readouts *above* the SVG (paired with keyboard selection and the underlying data table), cap X-axis ticks to `3–4`, and ensure bottom sheets/drawers support `Escape`, focus return, `overscroll-behavior: contain`, and a `>= 44px` close button.
- **Express/static & catalog parity:** Keep Express and static builds (`dist/site/`) identical in copy and warnings, read visitor text from `wording.json`/`columns.json`/`plain_words.json`/`publishers.json` (never hardcoded in React), and keep Node-only modules out of browser bundles.

---

## 5. Federated Sister-Site Conventions (Cross-Site Reference Only)

When `dad_data` data feeds federated sister sites (`spicygov.ai`, `congress.spicygov.ai`, `app.spicy-regs.dev`, `ref.formspec.org`), respect each sister site's local design system while upholding shared journalistic guardrails: exact-ID verification before high-salience sanctions stamps, neutral publisher-attributed framing for advocacy scorecards, unified inline text diffs on `< 1024px` screens (keeping unaligned dollar amounts as separate multisets), and explicit `Official Record` / `Computed Connection` / `Unverified` provenance separation.

---

## 6. Pre-Merge Design, IA & Accessibility Self-Check

- [ ] **IA & Disclosure:** Fits `Finding`/`Question`/`Place`/`Measure`, folds into existing pages where appropriate, uses the single `Show the numbers / Hide the numbers` disclosure, and keeps internal IDs/hashes out of default prose.
- [ ] **Voice & 3-Rule Honesty:** Plain-English answer first, `"What don't we know?"` preserved, `Inconsistent` / `ChangedBox` / `Unusual, not proven wrong` distinct, catalog copy not hardcoded in React, zero composite scores.
- [ ] **Design System & WCAG 2.1 AA:** Zero red/green meaning cues (outside `--live` wait times), zero added icon sets, `>= 4.5:1` text / `>= 3.0:1` graphics & inputs, `:focus-visible` on light & `--night`, skip link, `prefers-reduced-motion`, and keyboard + table parity for charts/maps.
- [ ] **Mobile (`320px`/`390px`) & Parity:** `>= 44px × 44px` tap targets, zero horizontal overflow or scroll-towers, Express/static parity verified, and Playwright E2E/static smoke checks pass.
