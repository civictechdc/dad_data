/**
 * Two looks at what the records lack: the survey's numbers that whole states leave out, and the offices whose voting
 * equipment can't be compared between two sources.
 */
import { statePath } from '../places.js';
import { is50StateOrDc, str, type CoreStore } from './core-store.js';
import { COUNT_WORDS } from './held-back.js';
import { countStates, joinWords } from './narrative.js';
import { kindOf, OFFICE_COLUMNS, type Count, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { DataPanel } from './types.js';

type Row = Record<string, unknown>;

const n = (v: number) => v.toLocaleString('en-US');
const upperFirst = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const nameOf = (store: CoreStore, abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
const byName = (store: CoreStore) => (a: string, b: string) => nameOf(store, a).localeCompare(nameOf(store, b));

/** The counts that an office is asked for. An empty row for "other" outcomes isn't a missing one: most offices have nothing to put in it. */
const COUNTS = (Object.keys(OFFICE_COLUMNS) as Count[]).filter((count) => count !== 'provisionalOther');
const applies = (o: Office, count: Count) => o[count] != null || !o.notApplicable?.has(count);

/** The states where a question applies to at least one office and no office has a usable number. In `given` some office did give one. */
function statesWithout(store: CoreStore, count: Count) {
  const [states, given]: [string[], string[]] = [[], []];
  for (const abbr of [...store.statesByAbbr.keys()].filter((a) => is50StateOrDc(store, a)).sort(byName(store))) {
    const asked = (store.officesByStateYear.get(`${store.latestYear}:${abbr}`) ?? []).filter((o) => applies(o, count));
    if (asked.length === 0 || asked.some((o) => o[count] != null)) continue;
    (asked.some((o) => o.readAsNone?.has(count)) ? given : states).push(abbr);
  }
  return { count, states, given };
}

export function missingForStatesPanels(store: CoreStore): DataPanel[] {
  const all = COUNTS.map((count) => statesWithout(store, count));
  const rows = all.filter((r) => r.states.length > 0).sort((a, b) => b.states.length - a.states.length);
  if (rows.length === 0) return [];
  const names = (abbrs: string[]) => joinWords(abbrs.map((abbr) => nameOf(store, abbr)));
  const lacks = new Map<string, number>();
  for (const abbr of rows.flatMap((r) => r.states)) lacks.set(abbr, (lacks.get(abbr) ?? 0) + 1);
  const most = Math.max(...lacks.values());
  const worst = [...lacks.keys()].filter((abbr) => lacks.get(abbr) === most).sort(byName(store));
  const unused = all.filter((r) => r.given.length > 0)
    .map((r) => ` ${names(r.given)} did give numbers of ${COUNT_WORDS[kindOf(r.count)]}, but they don’t look like real counts, so we don’t use them.`);
  return [
    {
      id: 'missing-for-states',
      eyebrow: `Federal election survey, ${store.latestYear}`,
      heading: 'Which numbers are missing for whole states?',
      text: `We looked at ${COUNTS.length} of the survey's counts, the ones that this site works with. For ${rows.length} of them, at least one state has no number at all: the question applies there, and none of its election offices gave one.${most > 1 ? ` ${names(worst)} ${worst.length > 1 ? 'each lack' : 'lacks'} the most: ${most} of the ${COUNTS.length}.` : ''}`,
      table: {
        columns: ['Number of', 'Missing for'],
        rows: rows.map(({ count, states }) => [
          { text: upperFirst(COUNT_WORDS[kindOf(count)]) },
          { text: `${countStates(states)}: ${names(states)}`, sort: states.length },
        ]),
      },
      // Washington votes by mail. It answered "not available" for its poll workers, and its comment says "no polling places".
      note: `Offices can mark a number as “not available” or leave it blank. Some do so where there is nothing to count, so a gap here isn’t always a number that someone failed to keep. Some say why in a comment.${unused.join('')}`,
      link: { label: 'Read the offices’ own comments', to: '/data/survey-office-comments' },
    },
  ];
}

const AUDIT_TABLE = 'verified-voting-dre-audit-2024-jurisdiction';
const loadAudit = (): Promise<Row[]> => loadOptionalParquetTable(AUDIT_TABLE, ['State_Abbr', 'dre_agreement_status']);

const offices = (some: number, all: number) => (all === 1 ? 'its only election office' : `${some === all ? 'all' : `${n(some)} of its`} ${n(all)} election offices`);

/** Where the two sources about voting machines can't be compared, state by state. */
export async function equipmentGapPanels(store: CoreStore, load = loadAudit): Promise<DataPanel[]> {
  const checked = (await load()).filter((r) => is50StateOrDc(store, str(r.State_Abbr)));
  const states = new Map<string, { all: number; blank: number; unmatched: number }>();
  for (const r of checked) {
    const s = states.get(str(r.State_Abbr)) ?? { all: 0, blank: 0, unmatched: 0 };
    s.all += 1;
    s.blank += Number(r.dre_agreement_status === 'eavs_missing');
    s.unmatched += Number(r.dre_agreement_status === 'verifier_unmatched');
    states.set(str(r.State_Abbr), s);
  }
  const gaps = [...states].filter(([, s]) => s.blank + s.unmatched > 0).sort(([, a], [, b]) => b.blank + b.unmatched - a.blank - a.unmatched);
  if (gaps.length === 0) return [];
  const gap = gaps.reduce((sum, [, s]) => sum + s.blank + s.unmatched, 0);
  return [
    {
      id: 'equipment-gaps',
      eyebrow: `Federal election survey and Verified Voting, ${store.equipmentYear}`,
      heading: 'Where can’t we check the voting machines?',
      text: `Verified Voting, a nonprofit, keeps its own list of the voting machines in each place. We compare it with what ${n(checked.length)} election offices told the federal survey about machines without a paper record. For ${n(gap)} of them we can’t.`,
      table: {
        columns: ['State', 'Why we can’t'],
        rows: gaps.map(([abbr, s]) => [
          { text: nameOf(store, abbr), to: statePath(abbr) },
          {
            text: [
              s.blank ? `The survey’s question is blank for ${offices(s.blank, s.all)}.` : '',
              s.unmatched ? `Verified Voting’s list lacks ${offices(s.unmatched, s.all)}.` : '',
            ].filter(Boolean).join(' '),
            sort: s.blank + s.unmatched,
          },
        ]),
      },
      note: 'A blank answer to the survey doesn’t mean that an office had no paper record. It only means that we can’t compare.',
      link: { label: 'Open the check of every office', to: `/data/${AUDIT_TABLE}` },
    },
  ];
}
