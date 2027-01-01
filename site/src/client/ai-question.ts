import { quoteOf, UNUSUAL } from '../inconsistent';
import { isWithinState, WITHIN_STATE_STATE_PEERS } from '../within-state';
import type { CountyDetailResponse, InconsistentNumbers, StateDetailResponse, StateMeasureCompare, UnusualNumbers } from '../server/types';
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
        ? c.history.map((h) => {
            const tags = [
              (h.activeOnly || h.shown.activeOnly) && 'active voters only',
              h.unusualMeasures?.length ? `${UNUSUAL.toLowerCase()} count in ${h.unusualMeasures.map((k) => label(k) ?? k).join(', ')}` : '',
            ].filter(Boolean);
            return `${h.year}${tags.length ? ` (${tags.join('; ')})` : ''}: ${overTime.map((key) => `${label(key)}: ${h.shown[key] ?? 'No number'}`).join('; ')}`;
          })
        : [],
    notes: [
      c.shown.activeOnly && `Registered voters: ${c.shown.activeOnly}`,
      ...filedNotes(c.inconsistent),
      ...filedNotes(c.changed),
      ...filedNotes(c.unusual),
      ...(c.unknowns ?? []),
    ].filter((n): n is string => Boolean(n)),
  };
}

/** The inconsistent, changed, or unusual numbers, next to what they conflict with or what we use. */
function filedNotes(data: Pick<InconsistentNumbers | UnusualNumbers, 'note' | 'numbers' | 'reasons' | 'comments'> | null | undefined): string[] {
  if (!data) return [];
  const numbers = data.numbers.map((n) => `${n.label}: ${[`${n.filed} in the federal file`, ...n.others.map((o) => `${o.label}: ${o.value}`)].join('; ')}`);
  return [data.note, ...numbers, ...data.reasons, ...(data.comments ?? []).map(quoteOf)];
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
    notes: [
      s.kpis.shown.activeOnly && `Registered voters: ${s.kpis.shown.activeOnly}`,
      ...filedNotes(s.inconsistent),
      ...filedNotes(s.changed),
      ...filedNotes(s.unusualTotal),
    ].filter((n): n is string => Boolean(n)),
  };
}

const list = (heading: string, lines: string[]) => (lines.length > 0 ? `\n\n${heading}\n${lines.map((l) => `- ${l}`).join('\n')}` : '');

/** A message to paste into any AI assistant. It carries the numbers, so the assistant doesn't have to look them up or guess. */
export function aiMessage(place: PlaceFacts, question: string, siteAddress: string): string {
  const measures = place.measures.map((m) => {
    if (m.value === null) return `${m.label}: ${m.formattedValue}. ${m.plainSentence}`;
    const basis = m.activeOnly ? ' [active registered voters only]' : '';
    const unusualTag = m.usesUnusual ? ` [${UNUSUAL.toLowerCase()}]` : '';
    const comparedWith =
      place.comparedWith === 'similar counties' && isWithinState(m.key)
        ? WITHIN_STATE_STATE_PEERS
        : place.comparedWith;
    const standingNote =
      m.status === 'no_comparison' || (place.comparedWith === 'other states' && isWithinState(m.key))
        ? m.statusLabel.toLowerCase()
        : `${m.statusLabel.toLowerCase()}, next to ${comparedWith}`;
    return `${m.label}: ${m.formattedValue}${basis}${unusualTag} (${standingNote}). ${m.plainSentence} Source: ${m.source}.`;
  });
  return (
    `My question is about how elections were run in ${place.name}: ${question.trim()}` +
    list('How to answer:', [
      'Use plain, everyday words, and keep it short. I may be new to this.',
      "Use only the facts below. If they can't answer my question, say so instead of guessing.",
      'Say which numbers you used.',
      'Some facts have words where a number should be, such as “No number” or “Inconsistent”. That means there is no number we can use. It does not mean zero.',
      'A number marked “inconsistent” is what the federal file has, but it conflicts with other records. Say so if you use it, and never work anything out from it.',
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
