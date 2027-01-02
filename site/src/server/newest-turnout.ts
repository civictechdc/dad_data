/**
 * Turnout in the newest general election. The federal survey reports on an election months later, while the UF Election
 * Lab has every state within weeks. Some of its counts are only estimates, and its table says which.
 */
import { boolVal, cleanNumeric, computeQuantiles, str } from './analytics.js';
import { computeStateMetric, metricsByState, stateHeldBack, type CoreStore } from './core-store.js';
import { countStates, joinWords, perHundred, perHundredShort } from './narrative.js';
import { loadOptionalParquetTable } from './sources.js';
import { isEstimatedCount } from './turnout.js';
import { safeHttpUrl } from '../safe-url.js';
import { percent } from '../percent.js';
import type { SurveyToCome } from './survey-to-come.js';
import type { DataPanel, InconsistentNumber } from './types.js';

export const STATE_TURNOUT_TABLE = 'state-turnout';
export const STATE_TURNOUT_COLUMNS = ['Year', 'State_Abbr', 'ballots_counted', 'is_count_estimated', 'is_count_doubtful', 'count_status', 'count_source_url', 'turnout_rate'];
const PUBLISHER = { label: 'UF Election Lab, turnout in each state', href: 'https://election.lab.ufl.edu/voter-turnout/' };

/** Loads the optional `state-turnout` columns used by `readNewestTurnout`. */
export const loadStateTurnout = (
  loadOptional: typeof loadOptionalParquetTable = loadOptionalParquetTable,
): Promise<Array<Record<string, unknown>>> => loadOptional(STATE_TURNOUT_TABLE, STATE_TURNOUT_COLUMNS);

/** The state's ballots as the UF Election Lab counted them, unless that number is only the survey's own total again. */
export function outsideBallots(store: CoreStore, stateAbbr: string, year: number): InconsistentNumber['others'] {
  const count = cleanNumeric(store.mart1ByStateYear.get(`${year}:${stateAbbr}`)?.uf_total_ballots_counted);
  const survey = stateHeldBack(store, stateAbbr, year)?.filed?.ballots;
  return count && count !== survey ? [{ label: `UF Election Lab's ${isEstimatedCount(count) ? 'estimate' : 'count'}`, value: count.toLocaleString('en-US') }] : [];
}

interface StateTurnout {
  ballots: number;
  /** Of the citizens who could vote, from 0 to 1. */
  rate: number;
  isEstimate: boolean;
  /** What the Election Lab wrote on how final the count is. */
  status: string;
  /** The page that the count comes from. */
  source: string | null;
}

export interface NewestTurnout {
  year: number;
  byState: ReadonlyMap<string, StateTurnout>;
}

/** The newest election in the table, if the federal survey doesn't cover it yet. Null until a data release has the table. */
export function readNewestTurnout(rows: ReadonlyArray<Record<string, unknown>>, latestSurveyYear: number): NewestTurnout | null {
  const counted = rows.flatMap((r) => {
    if (boolVal(r.is_count_doubtful) === true) return [];
    const [year, abbr, ballots, rate] = [cleanNumeric(r.Year), str(r.State_Abbr).toUpperCase(), cleanNumeric(r.ballots_counted), cleanNumeric(r.turnout_rate, { maxRate: 1 })];
    if (!year || !abbr || !ballots || rate === null) return [];
    return [{ year, abbr, ballots, rate, isEstimate: boolVal(r.is_count_estimated) !== false, status: str(r.count_status), source: safeHttpUrl(r.count_source_url) }];
  });
  const year = Math.max(...counted.map((r) => r.year), latestSurveyYear);
  return year === latestSurveyYear ? null : { year, byState: new Map(counted.filter((r) => r.year === year).map(({ year: _, abbr, ...turnout }) => [abbr, turnout])) };
}

/** Whether the pages can point to turnout in the election that the survey hasn't reported on. */
export const withTurnout = (toCome: SurveyToCome | null, newest: NewestTurnout | null): SurveyToCome | null =>
  toCome && { ...toCome, hasTurnout: newest?.year === toCome.year };

/** The last election of the same kind: with a race for president, or without one. */
const lastLike = (year: number): number => year - 4;

const isCalledFinal = ({ status }: StateTurnout) => /^(official|final)$/i.test(status);
const finality = (t: StateTurnout): string => (t.isEstimate ? 'No, an estimate' : isCalledFinal(t) ? 'Yes' : t.status ? `Marked “${t.status}”` : 'Not said');

/** One line for a state's page. */
export function newestTurnoutOf(store: CoreStore, abbr: string, stateName: string): { text: string; source: { label: string; href: string } } | null {
  const newest = store.newestTurnout;
  const t = newest?.byState.get(abbr);
  if (!newest || !t) return null;
  const then = computeStateMetric(store, abbr, lastLike(newest.year), 'turnout_rate', 'uf_vep').value;
  const share = t.isEstimate ? `About ${percent(t.rate)}` : percent(t.rate, 1);
  return {
    text:
      `${share} of the citizens in ${stateName} who could vote did so in November ${newest.year}` +
      `${then === null ? '' : `, compared with ${percent(then, 1)} in ${lastLike(newest.year)}`}.` +
      (t.isEstimate ? ` The ${newest.year} number rests on an estimate of ${t.ballots.toLocaleString('en-US')} ballots, and not on a final count.` : ''),
    source: t.source && !t.isEstimate ? { label: `Where the ${newest.year} count comes from`, href: t.source } : PUBLISHER,
  };
}

/** Every state's turnout in the newest election, next to the last one of the same kind. */
export function newestTurnoutPanels(store: CoreStore): DataPanel[] {
  const newest = store.newestTurnout;
  if (!newest) return [];
  const { year, byState } = newest;
  const then = metricsByState(store, lastLike(year), 'turnout_rate', 'uf_vep');
  const states = [...byState].map(([abbr, t]) => ({ abbr, ...t, then: then.get(abbr)?.value ?? null })).sort((a, b) => b.rate - a.rate);
  const median = (rates: number[]) => computeQuantiles(rates)!.median;
  const thenRates = states.flatMap((s) => s.then ?? []);
  const estimates = states.filter((s) => s.isEstimate);
  const names = (list: typeof states) => joinWords(list.map((s) => store.statesByAbbr.get(s.abbr)?.name ?? s.abbr).sort());
  const roundButFinal = estimates.filter(isCalledFinal);
  return [
    {
      id: 'newest-turnout',
      eyebrow: `UF Election Lab, November ${year}`,
      heading: `How many people voted in November ${year}?`,
      text:
        `${countStates([...byState.keys()])} counted about ${(states.reduce((sum, s) => sum + s.ballots, 0) / 1e6).toFixed(1)} million ballots. ` +
        `In the typical state, ${perHundred(median(states.map((s) => s.rate)))} eligible citizens voted.` +
        (thenRates.length > 0 ? ` In ${lastLike(year)}, also ${year % 4 === 0 ? 'with' : 'without'} a race for president, it was ${perHundredShort(median(thenRates))}.` : ''),
      table: {
        firstRows: 10,
        columns: ['State', `Voted in ${year}`, `Voted in ${lastLike(year)}`, 'Change', `Ballots, ${year}`, 'Is that count final?'],
        rows: states.map((s) => [
          { text: store.statesByAbbr.get(s.abbr)?.name ?? s.abbr, to: `/places/${s.abbr}` },
          { text: percent(s.rate, 1), sort: s.rate },
          s.then === null ? { text: 'No number', missing: true as const } : { text: percent(s.then, 1), sort: s.then },
          s.then === null ? { text: 'No number', missing: true as const } : { text: pointsApart(s.rate, s.then), sort: s.rate - s.then },
          { text: s.ballots.toLocaleString('en-US'), sort: s.ballots },
          { text: finality(s), ...(s.source && !s.isEstimate ? { href: s.source } : {}) },
        ]),
      },
      note:
        'The shares are of eligible citizens: people aged 18 and over, without noncitizens and people who can’t vote because of a felony. The Election Lab estimates how many there are. ' +
        (estimates.length > 0
          ? `In ${countStates(estimates.map((s) => s.abbr))} the number of ballots is an estimate too, because the state hadn’t finished its count or doesn’t report all ballots. A small change there may not be real. `
          : '') +
        (roundButFinal.length > 0 ? `For ${names(roundButFinal)}, the Election Lab calls the count official, but it is a round number, so we take it for an estimate. ` : '') +
        'A count that isn’t an estimate links to the page it comes from. The federal survey’s own numbers for this election aren’t out yet.',
      source: PUBLISHER,
    },
  ];
}

/** From the two shares as the table shows them, so that a reader who subtracts one from the other gets the same. */
function pointsApart(now: number, then: number): string {
  const change = (Number.parseFloat(percent(now, 1)) - Number.parseFloat(percent(then, 1))).toFixed(1);
  return /^-?0\.0$/.test(change) ? 'No change' : `${change.startsWith('-') ? '−' : '+'}${change.replace('-', '')} points`;
}
