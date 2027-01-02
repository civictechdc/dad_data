/**
 * What the site's pages say, as entries for search: every chart and table on a topic page under its own heading, every rule on a
 * state's page, and the site's own pages. Entry point: loadSearchAnswers. The wording comes from the pages themselves.
 */
import { SITE_PAGES } from '../site-pages.js';
import { STATE_NAME_BY_ABBR } from '../places.js';
import type { CoreStore } from './core-store.js';
import type { SearchIndex } from './search.js';
import { rulesOfState } from './state-rules.js';
import { buildTopicDetail } from './topic-pages.js';
import { ELECTION_RESULTS_BOX, ELECTION_RESULTS_TOPIC, SHOW_ELECTION_RESULTS, SHOW_LIVE_WAIT_TIMES, TOPICS } from './topics.js';
import type { DataPanel } from './types.js';

export type SearchAnswerEntry = NonNullable<SearchIndex['answers']>[number];

const STATE_NAMES = new Set(STATE_NAME_BY_ABBR.values());

/** The names of a panel's bars, lines and columns. Names of places aren't what the panel is about. */
function labelsOf(panel: DataPanel): string {
  return [
    panel.eyebrow,
    ...(panel.bars ?? []).filter((b) => !b.to && !STATE_NAMES.has(b.label)).map((b) => b.label),
    ...(panel.table?.columns ?? []),
    ...(panel.trend ?? []).flatMap((t) => [t.label, t.text]),
  ].join(' · ');
}

export const panelAnswers = (topic: { slug: string; name: string }, panels: readonly DataPanel[]): SearchAnswerEntry[] =>
  panels.map((p) => ({
    title: p.heading,
    from: topic.name,
    text: p.text,
    words: labelsOf(p),
    to: `/topics/${topic.slug}#panel-${p.id}-heading`,
  }));

/** One entry for each rule, with each state's own answer, as its page gives it. */
export function ruleAnswers(store: CoreStore): SearchAnswerEntry[] {
  const byRule = new Map<string, Array<{ abbr: string; value: string; text: string }>>();
  for (const st of store.statesByAbbr.values()) {
    if (st.isTerritory) continue;
    for (const r of rulesOfState(store, st.abbr, store.latestYear)) {
      const text = [`At the ${store.latestYear} election: ${r.value}`, r.since].filter(Boolean).map((s) => `${s}.`).join(' ');
      byRule.set(r.label, [...(byRule.get(r.label) ?? []), { abbr: st.abbr, value: r.value, text }]);
    }
  }
  return [...byRule].map(([label, answers]) => ({
    title: label,
    from: 'Rules in each state',
    text: `Pick a state to see its rule at the ${store.latestYear} election, and whether it has changed since.`,
    words: [...new Set(answers.map((a) => a.value))].join(' · '),
    to: '/places#states',
    onStatePage: { section: 'rules-heading', texts: Object.fromEntries(answers.map((a) => [a.abbr, a.text])) },
  }));
}

const pageAnswers = (): SearchAnswerEntry[] =>
  SITE_PAGES.filter((p) => SHOW_LIVE_WAIT_TIMES || p.path !== '/wait-times').map((p) => ({
    title: p.title,
    from: 'About this site',
    text: p.description ?? '',
    names: p.names,
    to: p.path,
  }));

export async function loadSearchAnswers(store: CoreStore): Promise<SearchAnswerEntry[]> {
  const topics = await Promise.all(TOPICS.map(async (t) => panelAnswers(t, (await buildTopicDetail(store, t.slug))?.panels ?? [])));
  const results = SHOW_ELECTION_RESULTS
    ? [{ ...ELECTION_RESULTS_BOX, from: 'Background', to: `/topics/${ELECTION_RESULTS_TOPIC}#results-heading` }]
    : [];
  return [...topics.flat(), ...ruleAnswers(store), ...results, ...pageAnswers()];
}
