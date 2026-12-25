// Survey numbers that are far from the same office's other surveys, where nothing shows that they are wrong. A page
// says so and keeps using them. The list is the public table survey_unusual_numbers.

import { countyPath, townPath } from '../places.js';
import { UNUSUAL } from '../inconsistent.js';
import { COUNT_OF, label, officeRow, SITE_QUESTIONS, type Row } from './changed-numbers.js';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import type { Count, Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { UnusualNumbers, VcuJurisdictionRow } from './types.js';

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
const say = (n: number) => n.toLocaleString('en-US');

/** The unusual numbers of an office that the pages use as filed. */
const ofOffice = (all: Map<string, Unusual[]>, office: Office) => (all.get(office.surveyRow) ?? []).filter((u) => office[u.count] === u.number);

function describe(found: Unusual[], name: string): UnusualNumbers | null {
  if (!found.length) return null;
  const one = found.length === 1;
  return {
    note: `${one ? 'One number' : `${found.length} numbers`} that ${name} reported ${one ? 'is' : 'are'} ${QUIET}. ${one ? 'It is' : 'They are'} far from its other surveys, but our checks found nothing that contradicts ${one ? 'it, so it counts' : 'them, so they count'} in our rates and totals.`,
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
    note: `${one ? 'One office' : `${say(places.length)} offices`} in ${name} reported numbers that are ${QUIET}. They are far from the same office's other surveys, but our checks found nothing that contradicts them, so they count in our rates and totals.`,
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
