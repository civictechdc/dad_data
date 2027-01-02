/**
 * `/topics/machines`: how people vote at the polls since 2006, and where that leaves no paper record to check,
 * from Verified Voting's list for each November election.
 */
import { statePath } from '../../places.js';
import { percent } from '../../percent.js';
import { is50StateOrDc, type CoreStore } from '../core-store.js';
import { countOf, joinWithLimit, perHundred, perHundredShort, yearSpan } from '../narrative.js';
import type { TrendLine } from '../survey-series.js';
import type { DataPanel } from '../types.js';
import { officesIn, VOTING_METHODS_TABLE, votersIn, withoutPaper, type VotingMethod } from '../voting-methods.js';

const FIRST_STATES = 10;

const shareOf = (part: VotingMethod[], whole: VotingMethod[]): number | null => {
  const total = votersIn(whole);
  return total > 0 ? votersIn(part) / total : null;
};

/** The share of a state's registered voters in places without a paper record: "62%", "under 1%" or "none". */
function shareText(rows: VotingMethod[]): { text: string; sort?: number; missing?: true } {
  const share = shareOf(withoutPaper(rows), rows);
  if (share === null) return { text: 'Not recorded', missing: true };
  return { text: share === 0 ? 'None' : share < 0.01 ? 'Under 1%' : percent(share), sort: share };
}

export function votingMethodsPanels(store: CoreStore): DataPanel[] {
  const rows = [...store.auditability.votingMethods.values()].flat().filter((r) => is50StateOrDc(store, r.state));
  const years = [...new Set(rows.map((r) => r.year))].sort((a, b) => a - b);
  if (years.length < 2) return [];
  const [first, before, latest] = [years[0]!, years.at(-2)!, years.at(-1)!];
  const shown = [...new Set([first, years[Math.floor(years.length / 2)]!, latest])];
  const list = (year: number, which: (r: VotingMethod) => boolean = () => true) => rows.filter((r) => r.year === year && which(r));
  const line = (label: string, which: (r: VotingMethod) => boolean): TrendLine => ({
    label,
    points: years.map((year) => ({ year, value: shareOf(list(year, which), list(year)), detail: countOf(officesIn(list(year, which)), 'election office') })),
  });
  // The chart has two colors, so two lines at most.
  const ways = [...new Set(list(latest).map((r) => r.method))].map((method) => line(method, (r) => r.method === method));
  const today = (l: TrendLine) => l.points.at(-1)?.value ?? null;
  const common = ways.sort((a, b) => (today(b) ?? -1) - (today(a) ?? -1)).slice(0, 2);
  const others = votersIn(list(latest)) > 0 ? 1 - common.reduce((sum, l) => sum + (today(l) ?? 0), 0) : null;

  const nameOf = (abbr: string) => store.statesByAbbr.get(abbr)?.name ?? abbr;
  const without = (year: number) => shareOf(withoutPaper(list(year)), list(year));
  const [withoutFirst, withoutLatest] = [without(first), without(latest)];
  const states = [...new Set(withoutPaper(rows).map((r) => r.state))].map((state) => {
    const own = rows.filter((r) => r.state === state);
    return { state, own, last: Math.max(...withoutPaper(own).map((r) => r.year)) };
  });
  const stillWithout = states.filter((s) => s.last === latest).map((s) => nameOf(s.state)).sort();
  const listed = [...new Set(list(latest).map((r) => r.state))];
  const sameVoters = listed.filter((state) => {
    const now = votersIn(list(latest, (r) => r.state === state));
    return now > 0 && now === votersIn(list(before, (r) => r.state === state));
  });

  return [
    {
      id: 'voting-methods',
      eyebrow: `Verified Voting, ${yearSpan([first, latest])}`,
      heading: 'How many voters live where voting in person leaves no paper record?',
      text:
        (withoutFirst === null
          ? `In ${first}, registered-voter counts were not recorded in the list. `
          : `In ${first}, ${perHundred(withoutFirst)} registered voters lived where voting in person left no paper record. `) +
        (stillWithout.length
          ? withoutLatest === null
            ? `In ${latest}, places without a paper record remained in ${joinWithLimit(stillWithout, 4)}, though registered-voter counts were not recorded. `
            : `In ${latest} it was ${perHundredShort(withoutLatest)}, all of them in ${joinWithLimit(stillWithout, 4)}. `
          : `In ${latest} there was no such place. `) +
        'With a paper record, officials can count the votes again without relying on the machine.',
      trend: [
        {
          label: 'No paper record',
          text: 'The share of registered voters who live where the usual way to vote in person on Election Day leaves no paper record.',
          lines: [line('No paper record', (r) => r.leavesPaper === false)],
        },
        {
          label: 'The two most common ways to vote',
          text: 'The share of registered voters by the usual way to vote in person on Election Day where they live.',
          lines: common,
          ...(others !== null && others > 0.0005 && { note: `In ${latest}, ${perHundred(others)} registered voters lived where another way was the usual one.` }),
        },
      ],
      table: {
        firstRows: FIRST_STATES,
        columns: ['State', ...shown.map((year) => `No paper record, ${year}`), 'Last election with such a place'],
        rows: states
          .sort((a, b) => b.last - a.last || nameOf(a.state).localeCompare(nameOf(b.state)))
          .map(({ state, own, last }) => [
            { text: nameOf(state), to: statePath(state) },
            ...shown.map((year) => shareText(own.filter((r) => r.year === year))),
            { text: last === latest ? `${last}, the newest list` : String(last), sort: last },
          ]),
      },
      note:
        'Each office counts by what most of its in-person voters use, and with all its registered voters, also those who vote by mail or not at all. ' +
        'A machine without a paper record that is only there for voters with disabilities or at the curb doesn’t count here. ' +
        `The states that aren’t in the table have had no such place since ${first}.` +
        (sameVoters.length > listed.length / 2 ? ` For most states, the list for ${latest} still has the number of registered voters from ${before}.` : ''),
      link: { label: 'See the numbers for every state', to: `/data/${VOTING_METHODS_TABLE}` },
    },
  ];
}
