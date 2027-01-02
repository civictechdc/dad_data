// Combine survey comparisons and individual reviews for place pages. Unusual counts stay in rates.

import { withArticle } from '../place-name.js';
import { countyPath, townPath } from '../places.js';
import { UNUSUAL } from '../inconsistent.js';
import { cleanNumeric, officeName, str } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { evidenceSignal, plainEvidence, possibleExplanations, type CorroborationAnchor } from './epistemic-signals.js';
import { COUNT_OF, label, SITE_QUESTIONS, type Row } from './changed-numbers.js';
import { loadDoubtful, mergeDoubtful } from './doubtful-numbers.js';
import { loadPostReleaseReviewKeys, postReleaseCellKey, postReleaseMeta } from './post-release-reviews.js';
import { qualifyUnusualMeasure, REPEATS_LEFT_OUT } from './site-integrity.js';
import { surveyColumnWords } from './errata-text.js';
import { capitalize } from './narrative.js';
import { comparedFiles } from './compared.js';
import { MEASURE_SPECS, type CoreStore, type CountyYearRecord } from './core-store.js';
import { commentsForAsked } from './office-comments.js';
import { CHECK_COLUMNS, isRateKey, kindOf, OFFICE_COLUMNS, officeRow, RATES, surveyNumber, type Count, type Office } from './offices.js';
import { wrongInState } from './held-back.js';
import { joinMeasures } from './place-notes.js';
import { inSentence } from './place-words.js';
import { loadCorrections, loadOptionalParquetTable } from './sources.js';
import type { ComparedFile, InconsistentNumber, StateMeasureCompare, UnusualNumbers, VcuJurisdictionRow } from './types.js';

// A question without a site count can be explained without flagging a related total or rate.
type Unusual = ({ count: Count; question?: 'remov_death' } | { count: null; question: string }) & {
  number: number;
  comparison?: string;
  anchor?: CorroborationAnchor;
  /** The office's other surveys. Missing for a number that is here only for another reason. */
  others: { lowest: number; highest: number; surveys: number } | null;
  /** Whether it is only the same office's, or state's, other surveys that make it unusual. */
  isAgainstSurveys: boolean;
  /** What we found when we compared it with something else, such as the office's other answers. */
  why: string | null;
  /** True when this note came from post-release manual reviews overlaid on top of the published release table. */
  postRelease?: boolean;
}

const stateRow = (stateAbbr: string) => `state|${stateAbbr}`;

const OPTIONAL = ['signal_tier', 'corroboration_anchor'] as const;
const BASE_COLUMNS = ['Year', 'level', 'eavs_row_id', 'State_Abbr', 'place_id', 'question', 'number',
  'lowest_other', 'highest_other', 'other_surveys', 'reason', 'evidence'];
export const UNUSUAL_QUESTIONS = [...SITE_QUESTIONS.questions, 'mail_count', 'dropbox_ev_tot', 'remov_death'];

/** The unusual numbers of each office's row, and of each state's total. */
export type UnusualByOffice = Map<string, Unusual[]>;

const filed = new WeakMap<Row[], UnusualByOffice>();
/** The table's sentence about the range that a page gives by itself. */
const RANGE = /The office's \d+ other surveys with a usable number have [\d,]+(?: to [\d,]+)?\.\s*/;

export async function loadUnusual(year: number): Promise<UnusualByOffice> {
  const published = await loadOptionalParquetTable('survey-unusual-numbers', [...BASE_COLUMNS, ...OPTIONAL],
    { questions: UNUSUAL_QUESTIONS, year, optionalColumns: [...OPTIONAL] });
  const cached = filed.get(published);
  if (cached) return cached;
  const [reviewed, postReleaseKeys] = await Promise.all([loadDoubtful(year), loadPostReleaseReviewKeys()]);
  const rows = mergeDoubtful(published, reviewed).map((row) =>
    postReleaseKeys.has(postReleaseCellKey(row))
      ? { ...row, _postRelease: true }
      : row,
  );
  const deaths = rows.some((row) => row.question === 'remov_death')
    ? await loadOptionalParquetTable('timeseries', ['Year', 'eavs_row_id', 'State_Abbr', 'FIPSCode', 'Jurisdiction_Name', 'remov_death'], { year })
    : [];
  const result = indexUnusual(rows, deaths, deaths.length ? loadCorrections() : []);
  filed.set(published, result);
  return result;
}

/** Keep comparisons for the filed death count only, after row and place exclusions. */
export function indexUnusual(rows: Row[], deathRows: Row[] = [], corrections: readonly Row[] = []): UnusualByOffice {
  const blanked = blankedNumbers(corrections, ['remov_death']);
  const deaths = new Map(deathRows.filter((row) => !blanked.onRow(row).size).map((row) => [officeRow(row), cleanNumeric(row.remov_death)]));
  const byOffice = new Map<string, Unusual[]>();
  for (const r of rows) {
    const death = r.question === 'remov_death';
    // A review can explicitly cover a part even when the total was left blank (Medina County, 2006).
    const count = death && r.reason !== 'checked_one_by_one' ? 'removed' : COUNT_OF.get(str(r.question));
    const number = cleanNumeric(r.number);
    if (number === null || (!count && (r.reason !== 'checked_one_by_one' || !surveyColumnWords(str(r.question))))) continue;
    if (death && (r.level !== 'office' || deaths.get(officeRow(r)) !== number ||
      blanked.inTotal(Number(r.Year), str(r.place_id)).size || blanked.inTotal(Number(r.Year), str(r.State_Abbr)).size)) continue;
    const signal = evidenceSignal(r);
    const lowest = cleanNumeric(r.lowest_other);
    const highest = cleanNumeric(r.highest_other);
    const surveys = cleanNumeric(r.other_surveys);
    const others = lowest !== null && highest !== null && lowest <= highest && surveys ? { lowest, highest, surveys } : null;
    const evidence = others ? str(r.evidence).replace(RANGE, '') : str(r.evidence);
    const found: Unusual = {
      ...(count ? { count, ...(death && { question: 'remov_death' as const }) } : { count: null, question: str(r.question) }),
      number,
      comparison: signal?.label,
      anchor: signal?.anchor,
      others,
      isAgainstSurveys: signal?.anchor === 'eavs_longitudinal',
      why: r.reason === 'far_from_other_surveys' && lowest !== null && highest !== null && surveys ? null : plainEvidence(evidence).trim() || null,
      ...(r._postRelease ? { postRelease: true } : {}),
    };
    const row = r.level === 'state' ? stateRow(str(r.State_Abbr)) : officeRow(r);
    const previous = byOffice.get(row);
    if (previous) previous.push(found);
    else byOffice.set(row, [found]);
  }
  return byOffice;
}

const explanationOf = (found: Unusual[]) => [...new Set(found.flatMap((u) => possibleExplanations(u.question ?? u.count!, u.anchor, u.number)))];
function nameOf(u: Unusual): string {
  if (u.question === 'remov_death') return 'Voters taken off the list after they died';
  return u.count === null ? capitalize(surveyColumnWords(u.question)!) : label(u.count);
}
const countsOf = (found: Unusual[]) => [...new Set(found.flatMap((u) => u.count && !u.question ? [u.count] : []))];

const QUIET = UNUSUAL.toLowerCase();

// Rates and worker ratios share these dependencies for unusual and corrected counts.
export function measureUses(key: string, matches: (count: Count) => boolean): boolean {
  if (isRateKey(key)) {
    const { part, whole } = RATES[key];
    return (part === 'dropBoxesCompared' ? matches('dropBoxes') || matches('dropBoxesEarly') : matches(part)) || matches(whole);
  }
  return key === 'voters_per_pollworker' && (['pollWorkers', 'electionDay', 'earlyVoting', 'ballots'] as const).some(matches);
}

/** Applies Decision A2 to measures resting on unusual counts, preserving visibility while removing unqualified extreme badges. */
export function tellUnusual(
  measures: StateMeasureCompare[],
  unusual: UnusualNumbers | null,
): { measures: StateMeasureCompare[]; doubtful: Set<string>; stoodOut: Set<string> } {
  const doubtful = new Set(
    measures
      .filter((m) => m.value !== null && unusual && measureUses(m.key, (count) => unusual.counts.includes(count)))
      .map((m) => m.key),
  );
  const stoodOut = new Set(
    measures
      .filter((m) => doubtful.has(m.key) && (m.status === 'higher' || m.status === 'lower'))
      .map((m) => m.key),
  );
  return {
    measures: measures.map((m) => qualifyUnusualMeasure(m, doubtful.has(m.key))),
    doubtful,
    stoodOut,
  };
}

/** Whether a place's unusual numbers affect the given rate or ratio (excluding partial sub-counts like death removals). */
export const usesUnusualMeasure = (found: readonly Unusual[], key: string) =>
  found.some((u) => !u.question && measureUses(key, (count) => count === u.count));

/** The counties where any office has an unusual filed count matching `matches`. */
export function countiesWithUnusualCount(
  store: CoreStore,
  all: UnusualByOffice,
  year: number,
  matches: (count: Count) => boolean,
): Set<string> {
  const offices = [...store.statesByAbbr.keys()].flatMap((abbr) => store.officesByStateYear.get(`${year}:${abbr}`) ?? []);
  return new Set(offices.flatMap((o) => (o.countyFips && ofOffice(all, o).some((u) => !u.question && u.count !== null && matches(u.count)) ? [o.countyFips] : [])));
}

const countiesCache = new WeakMap<CoreStore, WeakMap<UnusualByOffice, Map<string, ReadonlySet<string>>>>();

/** The counties whose number for this measure rests on an unusual one. Kept, because every county's page asks, for each measure. */
export function countiesWithUnusual(store: CoreStore, all: UnusualByOffice, key: string, year: number): ReadonlySet<string> {
  const byList = countiesCache.get(store) ?? new WeakMap<UnusualByOffice, Map<string, ReadonlySet<string>>>();
  countiesCache.set(store, byList);
  const kept = byList.get(all) ?? new Map<string, ReadonlySet<string>>();
  byList.set(all, kept);
  const asked = `${year}:${key}`;
  const counties = kept.get(asked) ?? countiesWithUnusualCount(store, all, year, (count) => measureUses(key, (c) => c === count));
  kept.set(asked, counties);
  return counties;
}

/** The ids of the places whose number for this measure rests on an unusual one, for tables that compare many places. */
export async function placesWithUnusual(store: CoreStore, level: 'county' | 'state' | 'town', key: string, year: number): Promise<Set<string>> {
  const all = await loadUnusual(year);
  const uses = (found: Unusual[]) => usesUnusualMeasure(found, key);
  if (level === 'state') return new Set([...store.statesByAbbr.keys()].filter((abbr) => uses((all.get(stateRow(abbr)) ?? []).filter((u) => u.count !== null && !wrongInState(year, abbr).has(kindOf(u.count))))));
  if (level === 'town') {
    const towns = [...store.statesByAbbr.keys()].flatMap((abbr) => store.vcuByStateYear.get(`${year}:${abbr}`) ?? []);
    return new Set(towns.filter((t) => store.officeOfTown.has(t) && uses(ofOffice(all, store.officeOfTown.get(t)!))).map((t) => t.canonicalGeoId));
  }
  // A copy, because callers add to it.
  return new Set(countiesWithUnusual(store, all, key, year));
}

const RATE_UNITS: ReadonlySet<string> = new Set(['percent', 'per1k']);

/** The sentences of a page's summary about measures that stay visible below without an extreme badge (Decision A2), or stand out by repeated ballots alone. */
export function notInSummary(measures: StateMeasureCompare[], stoodOut: ReadonlySet<string>): string {
  return [
    sayUnusual(measures.filter((m) => stoodOut.has(m.key))),
    measures.some((m) => m.onlyByRepeats && (m.status === 'higher' || m.status === 'lower') && !stoodOut.has(m.key) && !m.usesUnusual)
      ? REPEATS_LEFT_OUT
      : '',
  ].filter(Boolean).join(' ');
}

function sayUnusual(picked: StateMeasureCompare[]): string {
  if (!picked.length) return '';
  const isRate = (m: StateMeasureCompare) => RATE_UNITS.has(MEASURE_SPECS[m.key]?.unit ?? m.unit);
  const rates = picked.filter(isRate).map(inSentence);
  const other = picked.filter((m) => !isRate(m)).map(inSentence);
  const parts = [
    ...(rates.length ? [`the ${rates.length === 1 ? 'rate' : 'rates'} of ${joinMeasures(rates)}`] : []),
    ...other,
  ];
  const pronoun = picked.length === 1 ? 'it' : 'them';
  return `We also show ${joinMeasures(parts)} below. We don't call ${pronoun} higher or lower than most, or pick a finding by ${pronoun}, because a number behind ${pronoun} is ${QUIET}.`;
}
const say = (n: number) => n.toLocaleString('en-US');

/**
 * The unusual numbers of an office that the pages use as filed. The list is as old as the last release, and a number can
 * have been marked as inconsistent since. Then only that mark counts.
 */
export const ofOffice = (all: Map<string, Unusual[]>, office: Office) =>
  (all.get(office.surveyRow) ?? []).filter((u) => u.count === null || (
    (u.question === 'remov_death' || office[u.count] === u.number) && !office.held.has(kindOf(u.count)) && !office.official.has(kindOf(u.count))
  ));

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
  const postReleaseCount = found.filter((u) => u.postRelease).length;
  const postReleaseReviews = postReleaseMeta(postReleaseCount);
  return {
    note: `${one ? 'One number' : `${found.length} numbers`} that ${name} reported ${one ? 'is' : 'are'} ${QUIET}. ${found.every((u) => u.others && u.isAgainstSurveys) ? `${one ? 'It is' : 'They are'} far from its other surveys` : `${one ? 'It looks' : 'They look'} odd next to ${found.every((u) => u.isAgainstSurveys) ? 'other surveys' : `what we compared ${one ? 'it' : 'them'} with`}`}, without enough proof to declare ${one ? 'it' : 'them'} wrong. We keep ${one ? 'it' : 'them'} visible so you can examine ${one ? 'it' : 'them'}, and do not use ${one ? 'it' : 'them'} to select findings.`,
    counts: countsOf(found),
    explanations: explanationOf(found),
    numbers: found.map((u) => ({
      label: nameOf(u),
      comparison: u.comparison,
      filed: say(u.number),
      ...(yearsOf && u.count && !u.question && { years: yearsOf(u.count) }),
      ...(u.others && { range: { value: rangeOf(u.others), surveys: smallNumber(u.others.surveys) } }),
      others: u.others
        ? [{ label: `In its ${u.others.surveys} other surveys`, value: rangeOf(u.others) }]
        : mixed
          ? [{ label: 'In its other surveys', value: 'See “What we could compare” below' }]
          : [],
    })),
    reasons: found.flatMap((u) => (u.why ? [`${nameOf(u)}: ${u.why}`] : [])),
    places: [],
    files,
    ...(postReleaseReviews && { postReleaseReviews }),
  };
}

function describeOffices(all: Map<string, Unusual[]>, offices: readonly Office[], name: string, files: ComparedFile[], pathOf: (o: Office) => string | null): UnusualNumbers | null {
  const matches = offices.flatMap((office) => {
    const found = ofOffice(all, office);
    return found.length ? [{ office, found }] : [];
  });
  if (!matches.length) return null;
  const one = matches.length === 1;
  const told = matches.flatMap(({ found }) => found);
  const places = matches.map(({ office, found }) => ({
    name: officeName(office),
    path: pathOf(office),
    numbers: found.map((u) => {
      const comparison = [u.comparison, u.others && `${rangeOf(u.others)} in ${u.others.surveys} other surveys`, u.why].filter(Boolean).join('. ');
      // The evidence comes as whole sentences, the rest without a period.
      return `${nameOf(u)}, ${say(u.number)}${comparison ? ` — ${comparison}` : ''}`.replace(/\.?$/, '.');
    }).join(' '),
  }));
  const postReleaseCount = told.filter((u) => u.postRelease).length;
  const postReleaseReviews = postReleaseMeta(postReleaseCount);
  return {
    note: `${one ? 'One office' : `${say(places.length)} offices`} in ${name} reported numbers that are ${QUIET}. They look odd next to ${told.every((u) => u.isAgainstSurveys) ? "the same office's other surveys" : `what we compared them with${told.some((u) => u.isAgainstSurveys) ? ", such as the same office's other surveys" : ''}`}, without enough proof to declare them wrong. We keep them visible so you can examine them, and do not use them to select findings.`,
    counts: countsOf(told),
    explanations: explanationOf(told),
    numbers: [],
    reasons: [],
    places: places.sort((a, b) => a.name.localeCompare(b.name)),
    files,
    ...(postReleaseReviews && { postReleaseReviews }),
  };
}

const COLUMN_OF: Partial<Record<Count, string>> = { ...OFFICE_COLUMNS, ...CHECK_COLUMNS };

/** Adds what the offices wrote about their unusual numbers. */
async function withComments(told: UnusualNumbers | null, all: Map<string, Unusual[]>, offices: readonly Office[], year: number): Promise<UnusualNumbers | null> {
  if (!told) return null;
  const asked = offices.map((office) => ({ office, columns: ofOffice(all, office).flatMap((u) => u.question ?? COLUMN_OF[u.count!] ?? []) }));
  const comments = await commentsForAsked(asked, year, offices.length === 1);
  return comments.length ? { ...told, comments } : told;
}

const townsOf = (store: CoreStore, year: number, stateAbbr: string) =>
  new Map((store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? []).flatMap((t) => (store.officeOfTown.has(t) ? [[store.officeOfTown.get(t)!, t] as const] : [])));

export async function unusualInTown(store: CoreStore, town: VcuJurisdictionRow): Promise<UnusualNumbers | null> {
  const office = store.officeOfTown.get(town);
  if (!office) return null;
  const all = await loadUnusual(town.year);
  const told = describe(ofOffice(all, office), withArticle(town.jurisdictionName), comparedFiles(store.catalog, town.year, [], '', [office]), (count) =>
    otherYears(store, office, count, townPath(town.stateAbbr, town.canonicalGeoId)));
  return withComments(told, all, [office], town.year);
}

export async function unusualInCounty(store: CoreStore, county: CountyYearRecord): Promise<UnusualNumbers | null> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const all = await loadUnusual(county.year);
  const files = comparedFiles(store.catalog, county.year, [], '', offices);
  const towns = townsOf(store, county.year, county.stateAbbr);
  const told = offices.length === 1
    ? describe(ofOffice(all, offices[0]!), county.countyName, files, (count) => otherYears(store, offices[0]!, count, countyPath(county.stateAbbr, county.fips)))
    : describeOffices(all, offices, county.countyName, files, (o) => (towns.has(o) ? townPath(o.stateAbbr, towns.get(o)!.canonicalGeoId) : null));
  return withComments(told, all, offices, county.year);
}

export async function unusualInState(store: CoreStore, stateAbbr: string, stateName: string, year: number): Promise<{ offices: UnusualNumbers | null; total: UnusualNumbers | null }> {
  const towns = townsOf(store, year, stateAbbr);
  const pathOf = (o: Office) => (towns.has(o) ? townPath(stateAbbr, towns.get(o)!.canonicalGeoId) : o.countyFips && store.countyYearMap.has(`${year}:${o.countyFips}`) ? countyPath(stateAbbr, o.countyFips) : null);
  const all = await loadUnusual(year);
  const wrong = wrongInState(year, stateAbbr);
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const files = comparedFiles(store.catalog, year, [], '', offices);
  const own = (all.get(stateRow(stateAbbr)) ?? []).filter((u) => u.count === null || !wrong.has(kindOf(u.count)));
  return {
    offices: describeOffices(all, offices, stateName, files, pathOf),
    total: describe(own, `the offices in ${stateName} together`, files),
  };
}
