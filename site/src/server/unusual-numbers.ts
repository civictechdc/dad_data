// Survey numbers that are far from the same office's other surveys, where nothing shows that they are wrong. A page
// says so and keeps using them. The list is the public table survey_unusual_numbers.

import { countyPath, townPath } from '../places.js';
import { UNUSUAL } from '../inconsistent.js';
import { COUNT_OF, label, officeRow, SITE_QUESTIONS, type Row } from './changed-numbers.js';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import { isRateKey, kindOf, RATES, type Count, type Office } from './offices.js';
import { listOf } from './held-back.js';
import { loadOptionalParquetTable } from './sources.js';
import type { StateMeasureCompare, UnusualNumbers, VcuJurisdictionRow } from './types.js';

const COLUMNS = ['eavs_row_id', 'Year', 'question', 'number', 'lowest_other', 'highest_other', 'other_surveys'];

interface Unusual {
  count: Count;
  number: number;
  lowest: number;
  highest: number;
  surveys: number;
}

/** One election's unusual numbers, by survey row. Only the questions that the pages use. */
export async function loadUnusual(year: number): Promise<Map<string, Unusual[]>> {
  const rows: Row[] = await loadOptionalParquetTable('survey-unusual-numbers', COLUMNS, { ...SITE_QUESTIONS, year });
  const byOffice = new Map<string, Unusual[]>();
  for (const r of rows) {
    const found = { count: COUNT_OF.get(String(r.question))!, number: Number(r.number), lowest: Number(r.lowest_other), highest: Number(r.highest_other), surveys: Number(r.other_surveys) };
    byOffice.set(officeRow(r), [...(byOffice.get(officeRow(r)) ?? []), found]);
  }
  return byOffice;
}

const QUIET = UNUSUAL.toLowerCase();

/** Whether a measure is worked out from one of the place's unusual numbers. */
const uses = (key: string, unusual: UnusualNumbers | null) =>
  (isRateKey(key) ? [RATES[key].part, RATES[key].whole] : key === 'voters_per_pollworker' ? (['pollWorkers', 'electionDay', 'earlyVoting', 'ballots'] as const) : []).some((count) =>
    unusual?.counts.includes(count),
  );

/** Adds a line to each measure that rests on an unusual number, and lists those that would stand out because of it. */
export function tellUnusual(measures: StateMeasureCompare[], unusual: UnusualNumbers | null): { measures: StateMeasureCompare[]; doubtful: Set<string> } {
  const doubtful = new Set(measures.filter((m) => m.value !== null && uses(m.key, unusual)).map((m) => m.key));
  return {
    measures: measures.map((m) => (doubtful.has(m.key) ? { ...m, plainSentence: `${m.plainSentence} It uses a number that is ${QUIET}.` } : m)),
    doubtful,
  };
}

/** The sentence of a page's summary about what would stand out because of an unusual number. */
export function notInSummary(measures: StateMeasureCompare[], doubtful: ReadonlySet<string>): string {
  const names = measures.filter((m) => doubtful.has(m.key) && (m.status === 'higher' || m.status === 'lower')).map((m) => m.label.toLowerCase());
  return names.length ? `We leave out ${listOf(names)} here, because a number behind ${names.length === 1 ? 'it' : 'them'} is ${QUIET}.` : '';
}
const say = (n: number) => n.toLocaleString('en-US');

/**
 * The unusual numbers of an office that the pages use as filed. The list is as old as the last release, and a number can
 * have been marked as inconsistent since. Then only that mark counts.
 */
export const ofOffice = (all: Map<string, Unusual[]>, office: Office) =>
  (all.get(office.surveyRow) ?? []).filter((u) => office[u.count] === u.number && !office.held.has(kindOf(u.count)));

function describe(found: Unusual[], name: string): UnusualNumbers | null {
  if (!found.length) return null;
  const one = found.length === 1;
  return {
    note: `${one ? 'One number' : `${found.length} numbers`} that ${name} reported ${one ? 'is' : 'are'} ${QUIET}. ${one ? 'It is' : 'They are'} far from its other surveys, but our checks found nothing that contradicts ${one ? 'it' : 'them'}. So we keep ${one ? 'it' : 'them'} as reported.`,
    counts: found.map((u) => u.count),
    numbers: found.map((u) => ({
      label: label(u.count),
      filed: say(u.number),
      others: [{ label: `In its ${u.surveys} other surveys`, value: u.lowest === u.highest ? say(u.lowest) : `${say(u.lowest)} to ${say(u.highest)}` }],
    })),
    places: [],
  };
}

function describeOffices(all: Map<string, Unusual[]>, offices: readonly Office[], name: string, pathOf: (o: Office) => string | null): UnusualNumbers | null {
  const places = offices.flatMap((o) => {
    const found = ofOffice(all, o);
    return found.length ? [{ name: o.name, path: pathOf(o), numbers: found.map((u) => label(u.count)).join(', ') }] : [];
  });
  if (!places.length) return null;
  const one = places.length === 1;
  return {
    note: `${one ? 'One office' : `${say(places.length)} offices`} in ${name} reported numbers that are ${QUIET}. They are far from the same office's other surveys, but our checks found nothing that contradicts them. So we keep them as reported.`,
    counts: [...new Set(offices.flatMap((o) => ofOffice(all, o).map((u) => u.count)))],
    numbers: [],
    places: places.sort((a, b) => a.name.localeCompare(b.name)),
  };
}

const townsOf = (store: CoreStore, year: number, stateAbbr: string) =>
  new Map((store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? []).flatMap((t) => (store.officeOfTown.has(t) ? [[store.officeOfTown.get(t)!, t] as const] : [])));

export async function unusualInTown(store: CoreStore, town: VcuJurisdictionRow): Promise<UnusualNumbers | null> {
  const office = store.officeOfTown.get(town);
  return office ? describe(ofOffice(await loadUnusual(town.year), office), town.jurisdictionName) : null;
}

export async function unusualInCounty(store: CoreStore, county: CountyYearRecord): Promise<UnusualNumbers | null> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const all = await loadUnusual(county.year);
  if (offices.length === 1) return describe(ofOffice(all, offices[0]!), county.countyName);
  const towns = townsOf(store, county.year, county.stateAbbr);
  return describeOffices(all, offices, county.countyName, (o) => (towns.has(o) ? townPath(o.stateAbbr, towns.get(o)!.canonicalGeoId) : null));
}

export async function unusualInState(store: CoreStore, stateAbbr: string, stateName: string, year: number): Promise<UnusualNumbers | null> {
  const towns = townsOf(store, year, stateAbbr);
  const pathOf = (o: Office) => (towns.has(o) ? townPath(stateAbbr, towns.get(o)!.canonicalGeoId) : o.countyFips && store.countyYearMap.has(`${year}:${o.countyFips}`) ? countyPath(stateAbbr, o.countyFips) : null);
  return describeOffices(await loadUnusual(year), store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [], stateName, pathOf);
}
