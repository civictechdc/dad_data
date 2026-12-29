// Opening words of a place's page. They are built from the same measures that the page shows, and touch no files.

import { MEASURE_SPECS, MIN_TOWN_BASE, type CoreStore, type CountyYearRecord, getMetricFromCounty } from './core-store.js';
import { joinMeasures } from './place-notes.js';
import type { Metric } from './offices.js';
import type { MeasureUnit, PeerStatus, StateMeasureCompare } from './types.js';

/** What a place stands out in, as two short lists. Empty where it stands out in nothing. */
export function standsOutIn(measures: readonly StateMeasureCompare[], doubtful: ReadonlySet<string>): string {
  const list = (status: PeerStatus) => joinMeasures(measures.filter((m) => m.status === status && !doubtful.has(m.key)).map((m) => m.label.toLowerCase()));
  const [higher, lower] = [list('higher'), list('lower')];
  return [higher && `Higher than most: ${higher}.`, lower && `Lower than most: ${lower}.`].filter(Boolean).join(' ');
}

/** The first sentences of a county's or town's page. `peers` is what it is compared with, such as "similar counties". */
export function summaryOf(name: string, year: number, peers: string, measures: readonly StateMeasureCompare[], doubtful: ReadonlySet<string>, setAside: string): string {
  const lists = standsOutIn(measures, doubtful);
  if (lists) return [`In ${year}, ${name} differed from ${peers}.`, lists, setAside].filter(Boolean).join(' ');
  return `In ${year}, ${name} looked typical next to ${peers} on everything ${setAside ? `else. ${setAside}` : 'we could compare.'}`;
}

/**
 * A county's share of only a few ballots, said as the counts and not compared. One mail ballot sent and one back is not
 * "100 in every 100". Towns have the same limit. Null where the share can be compared.
 */
export function tooFewToCompare(key: string, unit: MeasureUnit, metric: Metric): Pick<StateMeasureCompare, 'status' | 'statusLabel' | 'plainSentence'> | null {
  const { value, numerator, denominator } = metric;
  if (unit !== 'percent' || value === null || numerator === null || !denominator || denominator >= MIN_TOWN_BASE) return null;
  const spec = MEASURE_SPECS[key]!;
  return {
    status: 'no_comparison',
    statusLabel: 'Too few to compare',
    plainSentence: `${numerator.toLocaleString('en-US')} of ${denominator.toLocaleString('en-US')} ${spec.nounPlural} ${spec.said}. That is too few to compare.`,
  };
}

/** "2004;2008;2010;2012" as "2004, 2008–2012". The survey runs every two years, so three in a row make a span. */
export function sayYears(years: string | null | undefined): string {
  if (!years) return 'All';
  const runs: string[][] = [];
  for (const year of years.split(/[;,]\s*/)) {
    const run = runs[runs.length - 1];
    if (run && Number(year) - Number(run[run.length - 1]) === 2) run.push(year);
    else runs.push([year]);
  }
  return runs.map((run) => (run.length > 2 ? `${run[0]}–${run[run.length - 1]}` : run.join(', '))).join(', ');
}

/** A rate for every 1,000 or 100,000. A count that isn't zero never reads as zero. */
export const perMany = (value: number): string => (value > 0 && value < 0.05 ? 'fewer than 0.1' : value.toFixed(1));

/** The measure that a state's county squares open on: rejected mail ballots, or the first one that its counties have numbers for. */
export const defaultGridMeasure = (store: CoreStore, counties: readonly CountyYearRecord[]): string => measureOfCounties(store, counties) ?? 'mail_rejection_rate';

/** Undefined where the state files one report, so that none of its areas has a number of its own. */
export function measureOfCounties(store: CoreStore, counties: readonly CountyYearRecord[]): string | undefined {
  // Where too few voters answered, a county's wait is the state's average, so it says nothing about the county.
  const has = (key: string) => counties.some((c) => (key !== 'wait_minutes' || store.waitsByFips.get(c.fips)?.of === 'county') && getMetricFromCounty(c, key).value !== null);
  return ['mail_rejection_rate', 'purge_rate', 'voters_per_polling_place', 'reporting_score'].find(has);
}

/** What an area of a state that reports as a whole has of its own. */
export function areaOfStatewideReport(stateName: string, areaName: string, wait: 'county' | 'state' | null): string {
  const own = wait === 'county' ? `we have its average wait to vote and ${stateName}'s voting rules` : wait === 'state' ? `we have only ${stateName}'s average wait to vote and its voting rules` : 'we have no numbers of its own';
  return `${stateName} reports to the federal survey as a whole, not area by area. For ${areaName}, ${own}.`;
}
