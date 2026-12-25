import type { CountyDetailResponse, StateDetailResponse, StateMeasureCompare } from '../server/types';
import { countyPath, statePath } from '../places';

/** What an AI assistant needs to know about one place. Every number comes from the place's own page. */
export interface PlaceFacts {
  name: string;
  path: string;
  year: number;
  comparedWith: string;
  measures: StateMeasureCompare[];
  registered: string | undefined;
  ballots: string | undefined;
  stateName: string;
  rules: Array<{ label: string; value: string }>;
  history: string[];
  notes: string[];
}

export function countyFacts(c: CountyDetailResponse): PlaceFacts {
  const label = (key: string) => c.measures.find((m) => m.key === key)?.label;
  const overTime = ['mail_rejection_rate', 'purge_rate'].filter((key) => label(key));
  return {
    name: `${c.countyName}, ${c.stateName}`,
    path: countyPath(c.stateAbbr, c.fips),
    year: c.year,
    comparedWith: 'similar counties',
    measures: c.measures,
    registered: c.shown.registered,
    ballots: c.shown.ballots,
    stateName: c.stateName,
    rules: c.rules,
    history:
      overTime.length > 0
        ? c.history.map((h) => `${h.year}: ${overTime.map((key) => `${label(key)}: ${h.shown[key] ?? 'No number'}`).join('; ')}`)
        : [],
    notes: [c.heldBack?.note, ...(c.unknowns ?? [])].filter((n): n is string => Boolean(n)),
  };
}

export function stateFacts(s: StateDetailResponse): PlaceFacts {
  return {
    name: s.stateName,
    path: statePath(s.stateAbbr),
    year: s.year,
    comparedWith: 'other states',
    measures: s.measures,
    registered: s.kpis.shown.registered,
    ballots: s.kpis.shown.ballots,
    stateName: s.stateName,
    rules: s.rules,
    history: [],
    notes: s.heldBack ? [s.heldBack.note] : [],
  };
}

const list = (heading: string, lines: string[]) => (lines.length > 0 ? `\n\n${heading}\n${lines.map((l) => `- ${l}`).join('\n')}` : '');

/** A message to paste into any AI assistant. It carries the numbers, so the assistant doesn't have to look them up or guess. */
export function aiMessage(place: PlaceFacts, question: string, siteAddress: string): string {
  const measures = place.measures.map((m) =>
    m.value === null
      ? `${m.label}: ${m.formattedValue}. ${m.plainSentence}`
      : `${m.label}: ${m.formattedValue} (${m.statusLabel.toLowerCase()}, next to ${place.comparedWith}). ${m.plainSentence} Source: ${m.source}.`,
  );
  return (
    `My question is about how elections were run in ${place.name}: ${question.trim()}` +
    list('How to answer:', [
      'Use plain, everyday words, and keep it short. I may be new to this.',
      "Use only the facts below. If they can't answer my question, say so instead of guessing.",
      'Say which numbers you used.',
      'Some facts have words where a number should be, such as “No number” or “Left out”. That means there is no number we can use. It does not mean zero.',
      '“Higher than most” and “lower than most” are not good or bad by themselves. They are a reason to ask why, not proof that anyone did something wrong.',
    ]) +
    list(`Facts about ${place.name} in the ${place.year} election, from ${siteAddress}${place.path}`, [
      ...(place.registered ? [`Registered voters: ${place.registered}`] : []),
      ...(place.ballots ? [`Ballots cast: ${place.ballots}`] : []),
      ...measures,
    ]) +
    list('Earlier elections:', place.history) +
    list(`${place.stateName} rules in effect for the ${place.year} election:`, 
      place.rules.map((r) => `${r.label}: ${r.value}`),
    ) +
    list('What to know about these records:', place.notes)
  );
}
