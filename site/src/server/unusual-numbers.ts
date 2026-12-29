// Survey numbers that are far from the same office's other surveys, where nothing shows that they are wrong. A page
// says so and keeps using them. The list is the public table survey_unusual_numbers.

import { countyPath, townPath } from '../places.js';
import { UNUSUAL } from '../inconsistent.js';
import { COUNT_OF, label, SITE_QUESTIONS, type Row } from './changed-numbers.js';
import { comparedFiles } from './compared.js';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import { isRateKey, kindOf, officeRow, RATES, surveyNumber, type Count, type Office } from './offices.js';
import { listOf, wrongInState } from './held-back.js';
import { loadOptionalParquetTable } from './sources.js';
import type { ComparedFile, InconsistentNumber, StateMeasureCompare, UnusualNumbers, VcuJurisdictionRow } from './types.js';

interface Unusual {
  count: Count;
  number: number;
  /** The office's other surveys. Missing for a number that is here only for another reason. */
  others: { lowest: number; highest: number; surveys: number } | null;
  /** Whether it is only the same office's, or state's, other surveys that make it unusual. */
  isAgainstSurveys: boolean;
  /** What we found when we compared it with something else, such as the office's other answers. */
  why: string | null;
}

const stateRow = (stateAbbr: string) => `state|${stateAbbr}`;

/** One election's unusual numbers, by survey row, and those of a whole state under `stateRow`. Only the questions that the pages use. */
export async function loadUnusual(year: number): Promise<Map<string, Unusual[]>> {
  const rows: Row[] = await loadOptionalParquetTable('survey-unusual-numbers', undefined, { ...SITE_QUESTIONS, year });
  const byOffice = new Map<string, Unusual[]>();
  for (const r of rows) {
    const found: Unusual = {
      count: COUNT_OF.get(String(r.question))!,
      number: Number(r.number),
      others: r.other_surveys == null ? null : { lowest: Number(r.lowest_other), highest: Number(r.highest_other), surveys: Number(r.other_surveys) },
      isAgainstSurveys: String(r.reason).endsWith('_other_surveys'),
      why: r.reason === 'far_from_other_surveys' ? null : String(r.evidence),
    };
    const row = r.level === 'state' ? stateRow(String(r.State_Abbr)) : officeRow(r);
    byOffice.set(row, [...(byOffice.get(row) ?? []), found]);
  }
  return byOffice;
}

const QUIET = UNUSUAL.toLowerCase();

// Rates and worker ratios share these dependencies for unusual and corrected counts.
export function measureUses(key: string, matches: (count: Count) => boolean): boolean {
  if (isRateKey(key)) return matches(RATES[key].part) || matches(RATES[key].whole);
  return key === 'voters_per_pollworker' && (['pollWorkers', 'electionDay', 'earlyVoting', 'ballots'] as const).some(matches);
}

/** Adds a line to each measure that rests on an unusual number, and lists those that would stand out because of it. */
export function tellUnusual(measures: StateMeasureCompare[], unusual: UnusualNumbers | null): { measures: StateMeasureCompare[]; doubtful: Set<string> } {
  const doubtful = new Set(measures.filter((m) => m.value !== null && unusual && measureUses(m.key, (count) => unusual.counts.includes(count))).map((m) => m.key));
  return {
    measures: measures.map((m) => (doubtful.has(m.key) ? { ...m, plainSentence: `${m.plainSentence} It uses a number that is ${QUIET}.` } : m)),
    doubtful,
  };
}

/** The ids of the places whose number for this measure rests on an unusual one, for tables that compare many places. */
export async function placesWithUnusual(store: CoreStore, level: 'county' | 'state' | 'town', key: string, year: number): Promise<Set<string>> {
  const all = await loadUnusual(year);
  const uses = (found: Unusual[]) => found.some((u) => measureUses(key, (count) => count === u.count));
  if (level === 'state') return new Set([...store.statesByAbbr.keys()].filter((abbr) => uses((all.get(stateRow(abbr)) ?? []).filter((u) => !wrongInState(year, abbr).has(kindOf(u.count))))));
  if (level === 'town') {
    const towns = [...store.statesByAbbr.keys()].flatMap((abbr) => store.vcuByStateYear.get(`${year}:${abbr}`) ?? []);
    return new Set(towns.filter((t) => store.officeOfTown.has(t) && uses(ofOffice(all, store.officeOfTown.get(t)!))).map((t) => t.canonicalGeoId));
  }
  const offices = [...store.statesByAbbr.keys()].flatMap((abbr) => store.officesByStateYear.get(`${year}:${abbr}`) ?? []);
  return new Set(offices.flatMap((o) => (o.countyFips && uses(ofOffice(all, o)) ? [o.countyFips] : [])));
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

/** The office's number in each of its other surveys, leaving out those that are marked as inconsistent. */
function otherYears(store: CoreStore, office: Office, count: Count, path: string): NonNullable<InconsistentNumber['years']> {
  return [...store.availableYears]
    .sort((a, b) => a - b)
    .filter((year) => year !== office.year)
    .flatMap((year) => {
      const then = store.officesByStateYear.get(`${year}:${office.stateAbbr}`)?.find((o) => o.code === office.code && (o.code !== o.countyFips || o.name === office.name));
      const number = then && !then.held.has(kindOf(count)) ? surveyNumber(then, count) : null;
      return number === null ? [] : [{ year, value: say(number), path: `${path}?year=${year}` }];
    });
}

const rangeOf = (o: { lowest: number; highest: number }) => (o.lowest === o.highest ? say(o.lowest) : `${say(o.lowest)} to ${say(o.highest)}`);
/** Numbers up to nine in words, as in running text. */
const smallNumber = (n: number) => ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'][n] ?? String(n);

export function describe(found: Unusual[], name: string, files: ComparedFile[] = [], yearsOf?: (count: Count) => InconsistentNumber['years']): UnusualNumbers | null {
  if (!found.length) return null;
  const one = found.length === 1;
  // Next to a number with a range, one without would look as if we had nothing to compare it with.
  const mixed = found.some((u) => u.others) && found.some((u) => u.why && !u.others);
  return {
    note: `${one ? 'One number' : `${found.length} numbers`} that ${name} reported ${one ? 'is' : 'are'} ${QUIET}. ${found.every((u) => u.others) ? `${one ? 'It is' : 'They are'} far from its other surveys` : `${one ? 'It looks' : 'They look'} odd next to ${found.every((u) => u.isAgainstSurveys) ? 'other surveys' : `what we compared ${one ? 'it' : 'them'} with`}`}, but nothing we found proves ${one ? 'it' : 'them'} wrong. So we keep ${one ? 'it' : 'them'} as reported.`,
    counts: found.map((u) => u.count),
    numbers: found.map((u) => ({
      label: label(u.count),
      filed: say(u.number),
      ...(yearsOf && { years: yearsOf(u.count) }),
      ...(u.others && { range: { value: rangeOf(u.others), surveys: smallNumber(u.others.surveys) } }),
      others: u.others
        ? [{ label: `In its ${u.others.surveys} other surveys`, value: rangeOf(u.others) }]
        : mixed
          ? [{ label: 'In its other surveys', value: 'See “What we could compare” below' }]
          : [],
    })),
    reasons: found.flatMap((u) => (u.why ? [`${label(u.count)}: ${u.why}`] : [])),
    places: [],
    files,
  };
}

function describeOffices(all: Map<string, Unusual[]>, offices: readonly Office[], name: string, files: ComparedFile[], pathOf: (o: Office) => string | null): UnusualNumbers | null {
  const places = offices.flatMap((o) => {
    const found = ofOffice(all, o);
    return found.length ? [{ name: o.name, path: pathOf(o), numbers: found.map((u) => label(u.count)).join(', ') }] : [];
  });
  if (!places.length) return null;
  const one = places.length === 1;
  const told = offices.flatMap((o) => ofOffice(all, o));
  return {
    note: `${one ? 'One office' : `${say(places.length)} offices`} in ${name} reported numbers that are ${QUIET}. They look odd next to ${told.every((u) => u.isAgainstSurveys) ? "the same office's other surveys" : `what we compared them with${told.some((u) => u.isAgainstSurveys) ? ", such as the same office's other surveys" : ''}`}, but nothing we found proves them wrong. So we keep them as reported.`,
    counts: [...new Set(told.map((u) => u.count))],
    numbers: [],
    reasons: [],
    places: places.sort((a, b) => a.name.localeCompare(b.name)),
    files,
  };
}

const townsOf = (store: CoreStore, year: number, stateAbbr: string) =>
  new Map((store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? []).flatMap((t) => (store.officeOfTown.has(t) ? [[store.officeOfTown.get(t)!, t] as const] : [])));

export async function unusualInTown(store: CoreStore, town: VcuJurisdictionRow): Promise<UnusualNumbers | null> {
  const office = store.officeOfTown.get(town);
  return office ? describe(ofOffice(await loadUnusual(town.year), office), town.jurisdictionName, comparedFiles(store.catalog, town.year, [], '', [office]), (count) =>
    otherYears(store, office, count, townPath(town.stateAbbr, town.canonicalGeoId))) : null;
}

export async function unusualInCounty(store: CoreStore, county: CountyYearRecord): Promise<UnusualNumbers | null> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const all = await loadUnusual(county.year);
  const files = comparedFiles(store.catalog, county.year, [], '', offices);
  if (offices.length === 1) return describe(ofOffice(all, offices[0]!), county.countyName, files, (count) => otherYears(store, offices[0]!, count, countyPath(county.stateAbbr, county.fips)));
  const towns = townsOf(store, county.year, county.stateAbbr);
  return describeOffices(all, offices, county.countyName, files, (o) => (towns.has(o) ? townPath(o.stateAbbr, towns.get(o)!.canonicalGeoId) : null));
}

export async function unusualInState(store: CoreStore, stateAbbr: string, stateName: string, year: number): Promise<{ offices: UnusualNumbers | null; total: UnusualNumbers | null }> {
  const towns = townsOf(store, year, stateAbbr);
  const pathOf = (o: Office) => (towns.has(o) ? townPath(stateAbbr, towns.get(o)!.canonicalGeoId) : o.countyFips && store.countyYearMap.has(`${year}:${o.countyFips}`) ? countyPath(stateAbbr, o.countyFips) : null);
  const all = await loadUnusual(year);
  const wrong = wrongInState(year, stateAbbr);
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const files = comparedFiles(store.catalog, year, [], '', offices);
  const own = (all.get(stateRow(stateAbbr)) ?? []).filter((u) => !wrong.has(kindOf(u.count)));
  return {
    offices: describeOffices(all, offices, stateName, files, pathOf),
    total: describe(own, `the offices in ${stateName} together`, files),
  };
}
