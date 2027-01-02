// A voter can send a mail ballot back and still vote another way, such as in person. The office then rejects the mail
// ballot, but the voter's vote counts. Some states report many of those, so a page says how many there are, and its
// opening doesn't rest on them.

import { cleanNumeric, formatMeasureValue, normalizeFips, str } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { MIN_TOWN_BASE, metricsByState, type CoreStore } from './core-store.js';
import { loadDoubtful, mergeDoubtful } from './doubtful-numbers.js';
import { joinWords, needSameBase, perHundred, perHundredNextTo } from './narrative.js';
import { addUp, heldIn, whyUnusable, type Metric, type Office } from './offices.js';
import { compareWithStates } from './peers.js';
import { addStateSensitiveUnusual } from './place-measures.js';
import { REPEATS_LEFT_OUT } from './site-integrity.js';
import { loadCorrections, loadOptionalParquetTable } from './sources.js';
import type { Area } from './state-rate-math.js';
import type { PeerComparison, PeerStatus, StateMeasureCompare } from './types.js';
import { loadUnusual, placesWithUnusual } from './unusual-numbers.js';

export { REPEATS_LEFT_OUT };

const RATE = 'mail_rejection_rate';
const REPEATS = 'mail_rej_othcounted';
type Row = Record<string, unknown>;

/** A page mentions them from this share of its rejected ballots on. */
export const WORTH_SAYING = 0.1;
/** A few ballots explain nothing. */
export const MIN_REPEATS = 11;

/** Indexed `mail_rej_othcounted` counts alongside row/total blanks and unusual flags so missing values are never coerced to 0. */
export interface RepeatIndex {
  /** Non-blanked, non-unusual filed counts (>= 0) keyed by `eavs_row_id` (genuine 0 is present; missing/-99/-88 is absent). */
  byRow: ReadonlyMap<string, number>;
  /** `eavs_row_id`s blanked in `corrections.csv` or flagged unusual for `mail_rej_othcounted`. */
  unusableRows: ReadonlySet<string>;
  /** True when `corrections.csv` blanks `mail_rej_othcounted` in the state or county total for `(year, areaId)`. */
  isBlankedInTotal: (year: number, areaId: string) => boolean;
  /** Unusual total-level `mail_rej_othcounted` values keyed by uppercase state abbr or 5-digit county FIPS. */
  unusualTotals: ReadonlyMap<string, ReadonlySet<number>>;
}

/** Pure indexer for `mail_rej_othcounted`, `corrections.csv` blanks, and `survey-unusual-numbers` / `doubtful_numbers.csv`. */
export function indexRepeats(rows: readonly Row[], corrections: readonly Row[] = [], unusualRows: readonly Row[] = []): RepeatIndex {
  const blanked = blankedNumbers(corrections, [REPEATS]);
  const unusualOffice = new Map<string, Set<number>>();
  const unusualTotals = new Map<string, Set<number>>();
  for (const u of unusualRows) {
    if (str(u.question) !== REPEATS) continue;
    const num = cleanNumeric(u.number);
    if (num === null) continue;
    if (u.level === 'office') {
      const id = str(u.eavs_row_id);
      if (!id) continue;
      const set = unusualOffice.get(id) ?? new Set<number>();
      set.add(num);
      unusualOffice.set(id, set);
    } else if (u.level === 'state') {
      const abbr = str(u.State_Abbr).toUpperCase();
      if (!abbr) continue;
      const set = unusualTotals.get(abbr) ?? new Set<number>();
      set.add(num);
      unusualTotals.set(abbr, set);
    } else if (u.level === 'county') {
      const fips = normalizeFips(u.place_id);
      if (!/^\d{5}$/.test(fips)) continue;
      const set = unusualTotals.get(fips) ?? new Set<number>();
      set.add(num);
      unusualTotals.set(fips, set);
    }
  }
  const byRow = new Map<string, number>();
  const unusableRows = new Set<string>();
  for (const r of rows) {
    const id = str(r.eavs_row_id);
    if (!id) continue;
    if (blanked.onRow(r).size) {
      unusableRows.add(id);
      continue;
    }
    const number = cleanNumeric(r[REPEATS]);
    if (number === null) continue;
    if (unusualOffice.get(id)?.has(number)) {
      unusableRows.add(id);
      continue;
    }
    byRow.set(id, number);
  }
  return {
    byRow,
    unusableRows,
    isBlankedInTotal: (year: number, areaId: string) => blanked.inTotal(year, areaId).size > 0,
    unusualTotals,
  };
}

const byTable = new WeakMap<Row[], RepeatIndex>();

/** Each office's rejected mail ballots from voters who already had another ballot accepted, by its row in the survey. */
export async function loadRepeats(year: number): Promise<RepeatIndex> {
  const rows = await loadOptionalParquetTable('timeseries', ['Year', 'eavs_row_id', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name', REPEATS], { year });
  const known = byTable.get(rows);
  if (known) return known;
  const [listed, checked] = rows.length
    ? await Promise.all([
        loadOptionalParquetTable(
          'survey-unusual-numbers',
          ['Year', 'level', 'eavs_row_id', 'State_Abbr', 'place_id', 'question', 'number'],
          { questions: [REPEATS], year },
        ),
        loadDoubtful(year),
      ])
    : [[], []];
  const indexed = indexRepeats(rows, rows.length ? loadCorrections() : [], mergeDoubtful(listed, checked));
  byTable.set(rows, indexed);
  return indexed;
}

/**
 * The repeats among the ballots that a place's rate counts, from the same offices. Fails closed (`null`) when:
 * - the counted offices are empty or don't add up to `rejected`,
 * - `mail_rej_othcounted` is blanked in `corrections.csv` (row or total) or flagged unusual,
 * - `rejected === 0` and any counted office is missing a genuine `0` in `mail_rej_othcounted` (e.g. `-88`/`-99`),
 * - any counted office with `mailRejected > 0` is missing `mail_rej_othcounted` (never coerced to 0), or
 * - any counted office reports `mail_rej_othcounted > mail_rej_tot` (never silently clamped).
 */
export function repeatsIn(
  offices: readonly Office[],
  area: Area,
  rejected: number | null,
  data: RepeatIndex,
  areaId?: string | null,
  year?: number,
): number | null {
  if (rejected === null || !Number.isFinite(rejected) || rejected < 0) return null;
  const targetYear = year ?? offices[0]?.year;
  if (areaId && targetYear !== undefined && data.isBlankedInTotal(targetYear, areaId)) return null;
  const counted = offices.filter((o) => whyUnusable(o, RATE, heldIn(o, area), o.rejected, o) === null);
  if (!counted.length || addUp(counted, RATE, area).numerator !== rejected) return null;
  let sum = 0;
  for (const o of counted) {
    const officeRej = o.mailRejected ?? 0;
    if (data.unusableRows.has(o.surveyRow)) return null;
    if (area === 'state' && o.countyFips && targetYear !== undefined && data.isBlankedInTotal(targetYear, o.countyFips)) {
      return null;
    }
    const rep = data.byRow.get(o.surveyRow);
    if (rep === undefined) {
      if (rejected === 0 || officeRej > 0) return null;
      continue;
    }
    if (!Number.isFinite(rep) || rep < 0 || rep > officeRej) return null;
    sum += rep;
  }
  if (sum > rejected) return null;
  if (areaId && data.unusualTotals.get(areaId.toUpperCase())?.has(sum)) return null;
  return sum;
}

/** How a rate of this place would compare, by the same rule as its own rate. */
type Compare = (rate: number) => PeerComparison;

export const amongStates = (store: CoreStore, abbr: string, year: number): Compare => (rate) =>
  compareWithStates(store, abbr, year, RATE, rate, metricsByState(store, year, RATE));

/**
 * The rejection rate of the remaining ballots `(N - R) / (D - R)`, and whether only repeats make it higher than most.
 * Fails closed (`null`) when repeats are too few, exceed `N`, or leave fewer than `MIN_TOWN_BASE` remaining ballots.
 */
export function withoutRepeats(
  rate: number,
  { numerator, denominator }: Pick<Metric, 'numerator' | 'denominator'>,
  repeats: number | null,
  compare: Compare,
): { rate: number; status: PeerStatus; label: string; onlyByRepeats: boolean } | null {
  if (
    numerator === null || denominator === null || repeats === null ||
    !Number.isFinite(numerator) || !Number.isFinite(denominator) || !Number.isFinite(repeats) ||
    numerator <= 0 || denominator <= 0 || repeats < MIN_REPEATS ||
    repeats > numerator || repeats / numerator < WORTH_SAYING
  ) return null;
  const remainingDen = denominator - repeats;
  if (remainingDen < MIN_TOWN_BASE) return null;
  const without = (numerator - repeats) / remainingDen;
  const cmpWithout = compare(without);
  return {
    rate: without,
    status: cmpWithout.status,
    label: cmpWithout.label,
    onlyByRepeats: compare(rate).status === 'higher' && cmpWithout.status !== 'higher',
  };
}

/** Formats a rate next to another on a shared base when both are >= 0.05%, keeping units aligned. */
function rateNextTo(rate: number, nextTo: number): string {
  return needSameBase(rate, nextTo) ? `about ${(rate * 100).toFixed(1)} in every 100` : perHundred(rate);
}

/** Formats "about 0.8 in every 100, not 2.5" or "none, not 2.5 in 100" without factor-of-10 or unit mismatches. */
export function formatRateDrop(without: number, orig: number): string {
  const low = rateNextTo(without, orig);
  const high = perHundredNextTo(orig, without);
  const lowBase = low.split(' in every ')[1];
  const [highNum, highBase] = high.split(' in ');
  const notHigh = lowBase && highBase && lowBase === highBase ? highNum! : high;
  return `${low}, not ${notHigh}`;
}

/** The line under a rate in a table: the rate without the repeats, and how that one compares. */
export function noteRepeats(m: Pick<Metric, 'value' | 'numerator' | 'denominator'>, repeats: number | null, compare: Compare): string | null {
  const without = m.value === null ? null : withoutRepeats(m.value, m, repeats, compare);
  if (!without) return null;
  const standing = without.status === 'no_comparison' ? '' : `, ${without.label.toLowerCase()}`;
  return `Without ${repeats!.toLocaleString('en-US')} ballots from voters who already had another ballot accepted: ${formatMeasureValue(without.rate, 'percent')}${standing}`;
}

/** Adds the repeats to the rate's sentence, and marks a rate that is higher than most only because of them. */
export function sayRepeats(m: StateMeasureCompare, repeats: number | null, compare: Compare): StateMeasureCompare {
  // Never append after Decision A2's trailing "See why." link or compute counterfactual math on unusual counts.
  if (m.usesUnusual || m.value === null) return m;
  const without = withoutRepeats(m.value, m, repeats, compare);
  if (!without) return m;
  const say = (n: number | null) => n!.toLocaleString('en-US');
  // Match the base `describeMeasure` chose for `m.value` (never jump backwards from per-1,000 to per-100).
  const sentenceUsesPer100 = m.value >= 0.0095 || (m.peerMedian != null && needSameBase(m.value, m.peerMedian));
  const withoutRateText = sentenceUsesPer100
    ? rateNextTo(without.rate, 0.01)
    : m.value >= 0.00095 && without.rate >= 0.00005 && without.rate < 0.00095
      ? `about ${(without.rate * 1000).toFixed(1)} in every 1,000`
      : perHundred(without.rate);
  const onlyByRepeats = m.status === 'higher' && without.onlyByRepeats;
  return {
    ...m,
    plainSentence: `${m.plainSentence} Of these ${say(m.numerator)} rejected ballots, ${say(repeats)} were from voters who already had another ballot accepted. Without those, ${withoutRateText} were rejected.`,
    ...(onlyByRepeats && { onlyByRepeats: true as const }),
  };
}

/** The measures of a page, with the repeats said next to its rate of rejected mail ballots. */
export async function tellRepeats<T extends { measures: StateMeasureCompare[] }>(
  offices: readonly Office[],
  area: Area,
  year: number,
  compare: Compare,
  told: T,
  areaId?: string | null,
): Promise<T> {
  const rate = told.measures.find((m) => m.key === RATE);
  if (!rate?.numerator || rate.numerator <= 0) return told;
  const said = sayRepeats(rate, repeatsIn(offices, area, rate.numerator, await loadRepeats(year), areaId, year), compare);
  return { ...told, measures: told.measures.map((m) => (m === rate ? said : m)) };
}

/** Formats the topic-page sentence for states that are higher than most only because of repeat ballots. */
export function formatStatesHighByRepeats(
  entries: readonly { name: string; rate: number; without: number; status: PeerStatus }[],
): string {
  if (!entries.length) return '';
  const items = entries.map(({ name, rate, without }) => `${name} (${formatRateDrop(without, rate)})`);
  const outcome = entries.every((e) => e.status === 'typical')
    ? 'be typical'
    : entries.every((e) => e.status === 'lower')
      ? 'be lower than most'
      : 'not be higher than most';
  return `Some were from voters who already had another ballot accepted. Without those ballots, the share rejected would ${outcome} in ${joinWords(items)}.`;
}

/** For a map of the rate: the states that are higher than most only because of the repeats. Empty for other measures. */
export async function statesHighByRepeats(store: CoreStore, year: number, measureKey: string = RATE): Promise<string> {
  if (measureKey !== RATE) return '';
  const [repeats, allUnusual, stateUnusual] = await Promise.all([
    loadRepeats(year),
    loadUnusual(year),
    placesWithUnusual(store, 'state', RATE, year),
  ]);
  const unusualStates = addStateSensitiveUnusual(store, RATE, year, allUnusual, stateUnusual);
  const rates = metricsByState(store, year, RATE);
  const states = [...store.statesByAbbr.values()].flatMap(({ abbr, name, isTerritory }) => {
    const rate = rates.get(abbr);
    if (isTerritory || unusualStates.has(abbr) || !rate || rate.value === null) return [];
    const offices = store.officesByStateYear.get(`${year}:${abbr}`) ?? [];
    const without = withoutRepeats(rate.value, rate, repeatsIn(offices, 'state', rate.numerator, repeats, abbr, year), amongStates(store, abbr, year));
    return without?.onlyByRepeats ? [{ name, rate: rate.value, without: without.rate, status: without.status }] : [];
  });
  return formatStatesHighByRepeats(states);
}

/** Loads the repeat-ballot index for `mail_rejection_rate`, or `undefined` for other measures. */
export async function loadExploreRepeats(measureKey: string, year: number): Promise<RepeatIndex | undefined> {
  return measureKey === RATE ? loadRepeats(year) : undefined;
}

/** Appends the repeat-ballot map note to a tile map when any state is high only by repeats. */
export async function withRepeatMapNote<T extends { note?: string }>(
  tileMap: T,
  store: CoreStore,
  year: number,
  measureKey: string,
): Promise<T> {
  const repeatsNote = await statesHighByRepeats(store, year, measureKey);
  return repeatsNote ? { ...tileMap, note: [tileMap.note, repeatsNote].filter(Boolean).join(' ') } : tileMap;
}
