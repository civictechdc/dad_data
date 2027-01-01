// What "Show the numbers" lists behind one of a place's numbers: the counts, whose voters they cover and why the rest are
// missing. Technical terms such as IQR and the survey's codes belong here, and not in the page's own sentences.

import { formatMeasureValue } from './analytics.js';
import { MEASURE_SPECS, ratioPlaces, usableIn, wordsFor, type CoreStore, type CountyYearRecord } from './core-store.js';
import { isSurvey, MISSING_LABEL } from './missing.js';
import { capitalize } from './narrative.js';
import { heldIn, isChecked, isRateKey, partOf, type Metric, type Missing, type Office } from './offices.js';
import { coverageOf, partOfPlace, purgeRates, type Area, type Part, type Spread, type Unit } from './state-rate-math.js';
import { percent } from '../percent.js';

export interface DataLine {
  label: string;
  value: string;
}

const count = (n: number) => n.toLocaleString('en-US');
/** Two decimals, because the ways to work out one rate can differ by less than a tenth of a point. */
const exact = (share: number) => percent(share, 2);
const ofVoters = (share: number) => `${percent(share, 1)} of voters`;

/**
 * What an office's answer means for its voters, with the survey's code. A blank has none, so it never passes for a −99.
 * The survey asks for −99 where a question applies but the office can't answer it. −88 says nothing about the law: an
 * office gives it for whatever doesn't apply to it, or isn't its practice. −77 is a question that it was told to skip.
 */
const REASON: Partial<Record<Missing, string>> = {
  not_available: 'Office has no number for this (−99)',
  not_applicable: 'Does not apply or valid skip (−88 or −77)',
  not_asked: 'Question not asked in this survey (−66)',
  not_reported: 'Left blank in the survey file',
};

const PLURAL: Record<Unit, string> = { county: 'counties', town: 'towns' };

/** The two published ways to work out how many voters were taken off the list, and a check against active voters that are not known to be wrong. */
function removalLines(offices: readonly Office[], area: Area): DataLine[] {
  const rates = purgeRates(offices.map((o) => (heldIn(o, area).has('active') ? { ...o, active: null } : o)));
  if (!rates) return [];
  const { removed, registered, eac, clc, active } = rates;
  return [
    { label: 'EAC formula: taken off ÷ registered, R ÷ T', value: `${exact(eac)} (${count(removed)} ÷ ${count(registered)})` },
    { label: 'CLC formula: taken off ÷ (registered + taken off), R ÷ (T + R)', value: `${exact(clc)} (${count(removed)} ÷ ${count(registered + removed)})` },
    ...(active ? [{ label: 'Check: taken off ÷ active registered, R ÷ A1b', value: `${exact(active.rate)} (${count(active.removed)} ÷ ${count(active.voters)})` }] : []),
  ];
}

/** Whose voters the number covers, and what the other offices gave instead. The shares add up to all of the voters. */
function coverageLines(parts: readonly Part[], metric: Metric, key: string, area: Area, nameOf: (county: string) => string | undefined): DataLine[] {
  const voters = parts.reduce((sum, p) => sum + p.size, 0);
  const { share, without, largestMissing } = coverageOf(parts);
  // A row for the whole state covers everyone, whatever the other rows gave.
  const isWhole = metric.value !== null && metric.coverage !== share;
  if (!voters || isWhole || (area === 'county' && !without.size)) return [];
  const used = parts.reduce((sum, p) => (p.missing === null ? sum + p.size : sum), 0);
  const reasons = [...without].filter(([, size]) => size > 0).sort((a, b) => b[1] - a[1]);
  const label = (why: Missing) => (isSurvey(key) && REASON[why]) || MISSING_LABEL[why];
  return [
    { label: 'Places with a number we can use', value: ofVoters(used / voters) },
    ...reasons.map(([why, size]) => ({ label: label(why), value: ofVoters(size / voters) })),
    ...(used && share !== used / voters ? [{ label: 'Covered, leaving out places with nothing to count', value: ofVoters(share) }] : []),
    ...(area === 'state' && used && largestMissing.share > 0
      ? [{ label: 'Largest county without a number', value: `${nameOf(largestMissing.county) ?? 'One office'}, ${ofVoters(largestMissing.share)}` }]
      : []),
  ];
}

const range = ({ p25, p75 }: Spread, key: string) => [p25, p75].map((v) => formatMeasureValue(v, MEASURE_SPECS[key]!.unit)).join(' to ');

/** How a state's counties or towns differ, in the words of the page itself. */
export const spreadLine = ({ spread }: Metric, key: string): DataLine | null =>
  spread ? { label: `Typical ${spread.unit} range (middle half of offices)`, value: range(spread, key) } : null;

function lines(metric: Metric, key: string, removals: DataLine[], coverage: DataLine[]): DataLine[] {
  const { formula, unit, nounPlural } = wordsFor(key, [metric]);
  const { value, numerator, denominator, denominatorBasis, spread } = metric;
  if (value === null && !coverage.length) return [];
  return [
    ...(removals.length ? removals : [{ label: 'Formula', value: formula }]),
    ...(!removals.length && numerator !== null && denominator !== null ? [{ label: 'Counts', value: `${count(numerator)} ÷ ${count(denominator)}` }] : []),
    ...(denominatorBasis ? [{ label: 'Divided by', value: `${capitalize(nounPlural)} (${denominatorBasis})` }] : []),
    ...(spread
      ? [
          { label: `Middle ${spread.unit}`, value: formatMeasureValue(spread.median, unit) },
          { label: `Middle half of ${PLURAL[spread.unit]} (IQR)`, value: `${range(spread, key)}, from ${count(spread.places)} ${PLURAL[spread.unit]}` },
        ]
      : []),
    ...coverage,
  ];
}

/** What is behind a number that is added up from these offices. */
function fromOffices(store: CoreStore, offices: readonly Office[], key: string, metric: Metric, area: Area): DataLine[] {
  if (!isRateKey(key) || !offices.length || !isChecked(key, offices[0]!.year)) return lines(metric, key, [], []);
  const parts = offices.map((o) => partOf(o, key, area));
  const nameOf = (county: string) => store.countiesByFips.get(county)?.name ?? offices.find((o) => o.code === county)?.name;
  const removals = key === 'purge_rate' && metric.value !== null ? removalLines(offices.filter((_, i) => parts[i]!.missing === null), area) : [];
  return lines(metric, key, removals, coverageLines(parts, metric, key, area, nameOf));
}

export function dataBehindState(store: CoreStore, stateAbbr: string, year: number, key: string, metric: Metric): DataLine[] {
  const ratio = ratioPlaces(store, stateAbbr, year, key);
  if (!ratio) return fromOffices(store, isRateKey(key) ? (usableIn(store, stateAbbr, year, key) ?? []) : [], key, metric, 'state');
  return lines(metric, key, [], coverageLines(ratio.places.map(partOfPlace), metric, key, 'state', (county) => store.countiesByFips.get(county)?.name));
}

export const dataBehindCounty = (store: CoreStore, { year, stateAbbr, fips }: CountyYearRecord, key: string, metric: Metric): DataLine[] =>
  fromOffices(store, (store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? []).filter((o) => o.countyFips === fips), key, metric, 'county');
