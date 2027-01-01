// Steadies the rates of small counties, where a few ballots move a rate a lot: a beta-binomial empirical Bayes estimate,
// fitted for each measure and year to every county with enough cases. The arithmetic is pure; the fits stay with the
// store. functions/prior_weight and functions/adjusted_rate have the same rules in SQL, and small-counties.test.ts runs
// their cases on the code below. An adjusted rate is for ranking. It never replaces the counts that a county filed.

import { wilsonInterval } from './analytics.js';
import { getMetricFromCounty, is50StateOrDc, type CoreStore } from './core-store.js';
import { isRateKey, RATES, type Metric } from './offices.js';
import { isGenuineSubsetMeasure } from './site-integrity.js';

/** A county with fewer cases than this doesn't say how much counties differ. */
export const MIN_CASES = 30;
/** Fewer counties than this don't either. */
const MIN_COUNTIES = 30;

/** The rate of all counties together, and how many cases it counts for when one county's rate is adjusted. */
export interface Typical {
  rate: number;
  weight: number;
}

export interface Cases {
  part: number;
  whole: number;
}

/**
 * How many cases the typical rate counts for: few where counties really differ, many where chance explains most of the
 * gaps. Method of moments, from the sums over the counties. Null where they differ no more than by chance.
 */
export function priorWeight(places: number, parts: number, wholes: number, squares: number, spread: number): number | null {
  if (!(places >= MIN_COUNTIES && wholes > places)) return null;
  const between = spread - (parts * parts) / wholes;
  const within = (parts - spread) / (wholes - places);
  const beyondChance = between - (places - 1) * within;
  return beyondChance > 0 ? ((wholes - squares / wholes) * within) / beyondChance : null;
}

/** The county's rate, moved toward the typical one by as much as its own few cases leave unsure. */
export function adjustedRate({ part, whole }: Cases, { rate, weight }: Typical): number | null {
  return whole > 0 && part >= 0 && part <= whole ? (part + rate * weight) / (whole + weight) : null;
}

export function fitTypical(counties: readonly Cases[]): Typical | null {
  let [places, parts, wholes, squares, spread] = [0, 0, 0, 0, 0];
  for (const { part, whole } of counties) {
    if (!(whole >= MIN_CASES && part >= 0 && part <= whole)) continue;
    places += 1;
    parts += part;
    wholes += whole;
    squares += whole * whole;
    spread += (part * part) / whole;
  }
  const weight = priorWeight(places, parts, wholes, squares, spread);
  return weight === null ? null : { rate: parts / wholes, weight };
}

/** Only genuine subset proportions can be adjusted with beta-binomial EB shrinkage (M10). */
export const isAdjustable = (key: string): boolean => isRateKey(key) && isGenuineSubsetMeasure(key);

const casesOf = ({ value, numerator, denominator }: Metric): Cases | null =>
  value === null || numerator === null || denominator === null ? null : { part: numerator, whole: denominator };

const fits = new WeakMap<CoreStore, Map<string, Typical | null>>();

/** The typical rate of a year's counties, from the clean ones with a rate that the site shows. */
export function typicalCounty(store: CoreStore, key: string, year: number, excludeFips?: ReadonlySet<string>): Typical | null {
  if (!isAdjustable(key)) return null;
  if (excludeFips && excludeFips.size > 0) {
    const counties = (store.countiesByYear.get(year) ?? []).filter(
      (c) => is50StateOrDc(store, c.stateAbbr) && !excludeFips.has(c.fips),
    );
    return fitTypical(counties.flatMap((c) => casesOf(getMetricFromCounty(c, key)) ?? []));
  }
  const known = fits.get(store) ?? new Map<string, Typical | null>();
  fits.set(store, known);
  const id = `${key}:${year}`;
  if (!known.has(id)) {
    const counties = (store.countiesByYear.get(year) ?? []).filter((c) => is50StateOrDc(store, c.stateAbbr));
    known.set(id, fitTypical(counties.flatMap((c) => casesOf(getMetricFromCounty(c, key)) ?? [])));
  }
  return known.get(id)!;
}

/** A county's rate adjusted for its size, in the measure's own unit. */
export function adjustedValue(metric: Metric, key: string, typical: Typical | null): number | null {
  const cases = casesOf(metric);
  const rate = cases && typical && adjustedRate(cases, typical);
  return rate === null || !isRateKey(key) ? null : rate * RATES[key].scale;
}

/**
 * The low end of a county's adjusted rate, in the measure's own unit: 97.5% of what its cases and the typical rate allow
 * is above it. Wilson's formula stands in for the beta distribution. For counties as big as `PLACE_LIMITS` asks, the two
 * are within about 1% of each other, and gave another answer in 2 of 8,526 cases from 2020 to 2024.
 */
export function lowEnd(metric: Metric, key: string, typical: Typical | null): number | null {
  const cases = casesOf(metric);
  if (!cases || !isRateKey(key)) return null;
  const { rate, weight } = typical ?? { rate: 0, weight: 0 };
  const low = wilsonInterval(cases.part + rate * weight, cases.whole + weight)?.low;
  return low === undefined ? null : low * RATES[key].scale;
}
