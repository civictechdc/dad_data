// A voter can send a mail ballot back and still vote another way, such as in person. The office then rejects the mail
// ballot, but the voter's vote counts. Some states report many of those, so a page says how many there are, and its
// opening doesn't rest on them.

import { cleanNumeric } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { metricsByState, type CoreStore } from './core-store.js';
import { joinWords, perHundred } from './narrative.js';
import { addUp, heldIn, officeRow, whyUnusable, type Metric, type Office } from './offices.js';
import { compareWithStates } from './peers.js';
import { loadCorrections, loadOptionalParquetTable } from './sources.js';
import type { Area } from './state-rate-math.js';
import type { PeerComparison, StateMeasureCompare } from './types.js';

const RATE = 'mail_rejection_rate';
const REPEATS = 'mail_rej_othcounted';
type Row = Record<string, unknown>;

/** A page mentions them from this share of its rejected ballots on. */
const WORTH_SAYING = 0.1;
/** A few ballots explain nothing. */
const MIN_REPEATS = 11;

/** What a page's opening says instead of calling the place higher than most. */
export const REPEATS_LEFT_OUT =
  'Here we leave out the rate of rejected mail ballots. It stands out only because of ballots from voters who already had another ballot accepted.';

const byTable = new WeakMap<Row[], Map<string, number>>();

/** Each office's rejected mail ballots from voters who already had another ballot accepted, by its row in the survey. */
async function loadRepeats(year: number): Promise<Map<string, number>> {
  const rows = await loadOptionalParquetTable('timeseries', ['Year', 'eavs_row_id', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name', REPEATS], { year });
  const known = byTable.get(rows);
  if (known) return known;
  const blanked = blankedNumbers(rows.length ? loadCorrections() : [], [REPEATS]);
  const repeats = new Map(rows.flatMap((r) => {
    const number = cleanNumeric(r[REPEATS]);
    return number && !blanked.onRow(r).size ? [[officeRow(r), number] as const] : [];
  }));
  byTable.set(rows, repeats);
  return repeats;
}

/**
 * The repeats among the ballots that a place's rate counts, from the same offices. Null where the offices don't add up
 * to the rate's own number, because then it isn't known which of them it counts.
 */
export function repeatsIn(offices: readonly Office[], area: Area, rejected: number | null, repeats: ReadonlyMap<string, number>): number | null {
  const counted = offices.filter((o) => whyUnusable(o, RATE, heldIn(o, area), o.rejected, o) === null);
  if (!rejected || addUp(counted, RATE, area).numerator !== rejected) return null;
  return counted.reduce((sum, o) => sum + Math.min(repeats.get(o.surveyRow) ?? 0, o.mailRejected ?? 0), 0);
}

/** How a rate of this place would compare, by the same rule as its own rate. */
type Compare = (rate: number) => PeerComparison;

export const amongStates = (store: CoreStore, abbr: string, year: number): Compare => (rate) =>
  compareWithStates(store, abbr, year, RATE, rate, metricsByState(store, year, RATE));

/** The rate without the repeats, and whether only they make it higher than most. Null where they are too few to matter. */
function withoutRepeats(rate: number, { numerator, denominator }: Pick<Metric, 'numerator' | 'denominator'>, repeats: number | null, compare: Compare): { rate: number; onlyByRepeats: boolean } | null {
  if (!numerator || !denominator || !repeats || repeats < MIN_REPEATS || repeats / numerator < WORTH_SAYING) return null;
  const without = (numerator - repeats) / denominator;
  return { rate: without, onlyByRepeats: compare(rate).status === 'higher' && compare(without).status !== 'higher' };
}

/** Adds the repeats to the rate's sentence, and marks a rate that is higher than most only because of them. */
export function sayRepeats(m: StateMeasureCompare, repeats: number | null, compare: Compare): StateMeasureCompare {
  const without = m.value === null ? null : withoutRepeats(m.value, m, repeats, compare);
  if (!without) return m;
  const say = (n: number | null) => n!.toLocaleString('en-US');
  return {
    ...m,
    plainSentence: `${m.plainSentence} Of these ${say(m.numerator)} rejected ballots, ${say(repeats)} were from voters who already had another ballot accepted. Without those, ${perHundred(without.rate)} were rejected.`,
    ...(without.onlyByRepeats && { onlyByRepeats: true as const }),
  };
}

/** The measures of a page, with the repeats said next to its rate of rejected mail ballots. */
export async function tellRepeats<T extends { measures: StateMeasureCompare[] }>(offices: readonly Office[], area: Area, year: number, compare: Compare, told: T): Promise<T> {
  const rate = told.measures.find((m) => m.key === RATE);
  if (!rate?.numerator) return told;
  const said = sayRepeats(rate, repeatsIn(offices, area, rate.numerator, await loadRepeats(year)), compare);
  return { ...told, measures: told.measures.map((m) => (m === rate ? said : m)) };
}

/** For a map of the rate: the states that are higher than most only because of the repeats. */
export async function statesHighByRepeats(store: CoreStore, year: number): Promise<string> {
  const repeats = await loadRepeats(year);
  const rates = metricsByState(store, year, RATE);
  const states = [...store.statesByAbbr.values()].flatMap(({ abbr, name, isTerritory }) => {
    const rate = rates.get(abbr);
    if (isTerritory || !rate || rate.value === null) return [];
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    const without = withoutRepeats(rate.value, rate, repeatsIn(offices, 'state', rate.numerator, repeats), amongStates(store, abbr, year));
    return without?.onlyByRepeats ? [`${name} (${perHundred(without.rate)}, not ${(rate.value * 100).toFixed(1)})`] : [];
  });
  return states.length
    ? `Some were from voters who already had another ballot accepted. Without those ballots, the share rejected would be typical in ${joinWords(states)}.`
    : '';
}
