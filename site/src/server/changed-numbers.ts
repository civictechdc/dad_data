// Survey numbers that our tables changed: the federal file has them on another office's row or mixes up 0 and no
// answer, or they can't be an answer. A page shows each one as the file has it, next to what we use and why. A total
// also changes where the state's own count takes the place of an office's number.
// The lists are the public tables survey_changed_values and survey_unanswered_numbers, which also hold the evidence.

import { comparedFiles } from './compared.js';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import { withArticle } from '../place-name.js';
import { countyPath, townPath } from '../places.js';
import { COUNT_WORDS, listOf, OWN_COUNT, type HeldCount } from './held-back.js';
import { CHECK_COLUMNS, kindOf, OFFICE_COLUMNS, officeRow, surveyNumber, type Count, type Office, type OfficeCounts } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { ChangedNumbers, ChangeList, InconsistentNumbers, VcuJurisdictionRow } from './types.js';

const COLUMNS = ['eavs_row_id', 'Year', 'question', 'filed_number', 'number', 'reason', 'evidence'];

interface Change {
  filed: number | null;
  number: number | null;
  /** Ordered intermediate values (raw -> moved -> final) when more than one correction touched this cell. */
  moved?: number | null;
  reasons: string[];
  evidence: string;
  tables: ChangeList[];
}

type Changes = Map<string, Map<Count, Change>>;
type Page = ChangedNumbers['places'][number];

export const COUNT_OF = new Map(Object.entries({ ...OFFICE_COLUMNS, ...CHECK_COLUMNS }).map(([count, column]) => [column as string, count as Count]));
const COUNTS = Object.keys(OFFICE_COLUMNS) as Count[];

/** Counts that the list of wrong numbers has no words for. */
const MORE_WORDS: Partial<Record<Count, string>> = {
  abroadSent: 'ballots sent out to military and overseas voters',
  abroadReturned: 'ballots sent back by military and overseas voters',
  abroadRejected: 'rejected ballots of military and overseas voters',
  provisionalCast: 'provisional ballots',
};
const words = (count: Count) => MORE_WORDS[count] ?? COUNT_WORDS[kindOf(count)];
export const label = (count: Count) => words(count).charAt(0).toUpperCase() + words(count).slice(1);
const say = (n: number | null) => n?.toLocaleString('en-US') ?? 'No number';

const read = new Map<number, { from: unknown[]; changes: Changes }>();
/** The part of the lists that the pages use. */
export const SITE_QUESTIONS: { questions: string[] } = { questions: Object.values(OFFICE_COLUMNS) };

/**
 * One election's changed numbers, by survey row. Only the questions that the pages use. A number can be changed
 * twice: put on its own row, and then read as no answer.
 */
export async function loadChanges(year: number): Promise<Changes> {
  const from = await Promise.all([
    loadOptionalParquetTable('survey-changed-values', COLUMNS, { ...SITE_QUESTIONS, year }),
    loadOptionalParquetTable('survey-unanswered-numbers', COLUMNS.filter((c) => c !== 'number'), { ...SITE_QUESTIONS, year }),
  ]);
  const last = read.get(year);
  if (last && from.every((rows, i) => rows === last.from[i])) return last.changes;
  const changes = mergeChanges(...from);
  read.set(year, { from, changes });
  return changes;
}

export type Row = Record<string, unknown>;

/** The counts that the answer tables read as no answer, by survey row. */
export function unansweredCounts(rows: Row[]): Map<string, Count[]> {
  const counts = new Map<string, Count[]>();
  for (const r of rows) counts.set(officeRow(r), [...(counts.get(officeRow(r)) ?? []), COUNT_OF.get(String(r.question))!]);
  return counts;
}

/** The counts that the answer tables read as no answer, by survey row and reason (`legal_minimum`, `whole_state`, etc.). */
export function unansweredByReason(rows: Row[]): Map<string, Map<Count, string>> {
  const byRow = new Map<string, Map<Count, string>>();
  for (const r of rows) {
    const count = COUNT_OF.get(String(r.question));
    if (!count) continue;
    const row = officeRow(r);
    const map = byRow.get(row) ?? new Map<Count, string>();
    map.set(count, String(r.reason ?? ''));
    byRow.set(row, map);
  }
  return byRow;
}

/** Clears unanswered survey counts that aren't held back, returning worked-out (`legal_minimum`) counts separately from zero placeholders. */
export function applyUnanswered(
  survey: OfficeCounts,
  byCount: ReadonlyMap<Count, string> | undefined,
  held: ReadonlySet<HeldCount>,
): Set<Count> {
  const readAsNone = new Set<Count>();
  if (!byCount) return readAsNone;
  for (const [count, reason] of byCount) {
    if (held.has(kindOf(count))) continue;
    survey[count] = null;
    if (reason === 'legal_minimum') readAsNone.add(count);
  }
  return readAsNone;
}

export function mergeChanges(moved: Row[], unanswered: Row[]): Changes {
  const changes: Changes = new Map();
  const lists: Array<[ChangeList, Row[]]> = [['survey-changed-values', moved], ['survey-unanswered-numbers', unanswered]];
  for (const [table, r] of lists.flatMap(([table, rows]) => rows.map((r) => [table, r] as const))) {
    const row = officeRow(r);
    const count = COUNT_OF.get(String(r.question))!;
    const ofRow = changes.get(row) ?? new Map<Count, Change>();
    changes.set(row, ofRow);
    const before = ofRow.get(count);
    const nextNumber = (r.number as number | null | undefined) ?? null;
    ofRow.set(count, {
      filed: before ? before.filed : (r.filed_number as number | null),
      number: nextNumber,
      ...(before && before.number !== before.filed && before.number !== nextNumber ? { moved: before.number } : {}),
      reasons: [...(before?.reasons ?? []), String(r.reason)],
      evidence: [before?.evidence, String(r.evidence)].filter(Boolean).join(' '),
      tables: [...(before?.tables ?? []), table],
    });
  }
  // A 0 that we put in and then read as no answer is empty in the file and here.
  for (const [row, ofRow] of changes) {
    for (const [count, c] of ofRow) if (c.filed === c.number) ofRow.delete(count);
    if (!ofRow.size) changes.delete(row);
  }
  return changes;
}

const zeros = (year: number) => `The federal survey file for ${year} has a 0 in places where nobody gave an answer.`;
const LISTS: ChangeList[] = ['survey-changed-values', 'survey-unanswered-numbers', 'survey-inconsistent-numbers'];
const PROBLEMS: Record<string, (year: number, ctx?: { name?: string; officeCount?: number }) => string> = {
  whole_state: (year, ctx) =>
    ctx?.name
      ? `Reported offices in ${ctx.name} have 0 for this item in the ${year} federal survey.`
      : `Every reporting office in the state has 0 for this item in the ${year} federal survey.`,
  parts_above_zero: zeros,
  other_numbers: zeros,
  above_total: (year) => `The federal survey file for ${year} has reasons for taking voters off the list that add up to more than everyone taken off.`,
  legal_minimum: (year) => `The federal survey file for ${year} has the same number of poll workers for each precinct or polling place in nearly all of the state, so it seems to be worked out and not counted.`,
  other_row: (year) => `The federal survey file for ${year} has some offices' numbers on other offices' rows.`,
  added_up_again: (year) => `The federal survey file for ${year} has totals that were added up with another office's numbers.`,
  zero_2006: (year) => `The federal survey file mixes up 0 and no answer in ${year}.`,
  state_count: (year) => `For some offices, the state's own count differs from the federal survey file for ${year}.`,
};
const problems = (reasons: string[], year: number, ctx?: { name?: string; officeCount?: number }) =>
  [...new Set(reasons.flatMap((r) => PROBLEMS[r]?.(year, ctx) ?? []))].join(' ');

/** What we did with the numbers. */
const verb = (tables: ReadonlySet<ChangeList>, numbers: string) =>
  tables.has('survey-changed-values') ? `We changed ${numbers}` : `We read ${numbers} as no answer`;

/** What the file has, next to any intermediate moved value (raw -> moved -> final) and what we use. */
const line = (count: Count, filed: number | null, used: number | null, moved?: number | null) => ({
  label: label(count),
  filed: say(filed),
  others: [
    ...(moved !== undefined && moved !== filed && moved !== used ? [{ label: 'After moving to its row', value: say(moved) }] : []),
    { label: 'What we use', value: say(used) },
  ],
});

/**
 * How one number of an office changed, or nothing if the page uses it as filed. A 0 that is also listed as
 * inconsistent stays in that box.
 */
function changeOf(changes: Changes, office: Office, count: Count): Change | undefined {
  const change = changes.get(office.surveyRow)?.get(count);
  const number = surveyNumber(office, count);
  return change && change.filed !== number ? { ...change, number } : undefined;
}

/** The changed numbers of a place with one office. */
function ofOffice(store: CoreStore, changes: Changes, office: Office, counts: readonly Count[], name: string): ChangedNumbers | null {
  const list = counts.flatMap((count): Array<[Count, Change]> => {
    const change = changeOf(changes, office, count);
    return change ? [[count, change]] : [];
  });
  if (!list.length) return null;
  const tables = new Set(list.flatMap(([, c]) => c.tables));
  const byEvidence = new Map<string, Count[]>();
  for (const [count, { evidence }] of list) byEvidence.set(evidence, [...(byEvidence.get(evidence) ?? []), count]);
  return {
    note: `${problems(list.flatMap(([, c]) => c.reasons), office.year)} ${verb(tables, `${list.length === 1 ? 'this number' : 'these numbers'} of ${name}`)}.`,
    numbers: list.map(([count, c]) => line(count, c.filed, c.number, c.moved)),
    reasons: [...byEvidence].map(([evidence, counts]) => (byEvidence.size === 1 ? evidence : `${label(counts[0]!)}${counts.slice(1).map((c) => `, ${words(c)}`).join('')}: ${evidence}`)),
    places: [],
    tables: [...tables],
    files: comparedFiles(store.catalog, office.year, [], '', [office]),
  };
}

/**
 * How one number of an office changed on its way into a total. The state's own count takes the place of a wrong one. A
 * number that we read as no answer counts for nothing there, even where the office's own page shows it as inconsistent.
 */
function changeInTotal(changes: Changes, office: Office, count: Count): Change | undefined {
  const change = changes.get(office.surveyRow)?.get(count);
  if (office.official.has(kindOf(count))) {
    const moved = change && change.number !== change.filed ? change.number : undefined;
    return {
      filed: change ? change.filed : surveyNumber(office, count),
      ...(moved !== undefined ? { moved } : {}),
      number: office[count] ?? null,
      reasons: ['state_count'],
      evidence: '',
      tables: ['survey-inconsistent-numbers'],
    };
  }
  return change?.number === null ? change : changeOf(changes, office, count);
}

/** What we did with the numbers of a place's offices, by how many offices. */
function didWith(behind: Record<ChangeList, ReadonlySet<Office>>, name: string): string {
  const say: Record<ChangeList, (offices: string) => string> = {
    'survey-unanswered-numbers': (offices) => `treat numbers of ${offices} as left blank`,
    'survey-changed-values': (offices) => `changed numbers of ${offices}`,
    'survey-inconsistent-numbers': (offices) => `use the state's own count for ${offices}`,
  };
  const did = (Object.keys(say) as ChangeList[]).filter((table) => behind[table].size);
  return `We ${listOf(did.map((table, i) => {
    const n = behind[table].size;
    return say[table](`${n === 1 ? 'one office' : `${n.toLocaleString('en-US')} offices`}${i === 0 ? ` in ${name}` : ''}`);
  }))}`;
}

/** The totals that changed because numbers of their offices did. Numbers that only traded places inside don't count. */
function ofTotals(store: CoreStore, changes: Changes, offices: readonly Office[], counts: readonly Count[], name: string, pages: ReadonlyMap<Office, Page>): ChangedNumbers | null {
  const behind: Record<ChangeList, Set<Office>> = { 'survey-changed-values': new Set(), 'survey-unanswered-numbers': new Set(), 'survey-inconsistent-numbers': new Set() };
  const reasons: string[] = [];
  const numbers = counts.flatMap((count) => {
    let used: number | null = null;
    let filed: number | null = null;
    const changed: Array<[Office, Change]> = [];
    for (const office of offices) {
      const number = surveyNumber(office, count);
      const change = changeInTotal(changes, office, count);
      if (change) changed.push([office, change]);
      const [before, after] = change ? [change.filed, change.number] : [number, number];
      if (after !== null) used = (used ?? 0) + after;
      if (before !== null) filed = (filed ?? 0) + before;
    }
    if (!changed.length || used === filed) return [];
    // Where the other changes only traded numbers, the state's own counts alone make the difference. An office can have both.
    const ownCounts = changed.filter(([office]) => office.official.has(kindOf(count)));
    const isTrade = changed.reduce((sum, [office, c]) => sum + ((office.official.has(kindOf(count)) ? surveyNumber(office, count) : c.number) ?? 0) - (c.filed ?? 0), 0) === 0;
    for (const [office, c] of ownCounts.length && isTrade ? ownCounts : changed) {
      reasons.push(...c.reasons);
      for (const table of c.tables) behind[table].add(office);
    }
    return [line(count, filed, used)];
  });
  if (!numbers.length) return null;
  const places = LISTS.flatMap((table) => [...behind[table]].flatMap((o) => pages.get(o) ?? []));
  const wholeStateOnly = reasons.length > 0 && reasons.every((r) => r === 'whole_state');
  const note = wholeStateOnly
    ? `${problems(reasons, offices[0]!.year, { name, officeCount: offices.length })} We treated those zeros as missing rather than zero, which changes ${numbers.length === 1 ? 'this total' : 'these totals'}.`
    : `${problems(reasons, offices[0]!.year, { name, officeCount: offices.length })} ${didWith(behind, name)}, which changes ${numbers.length === 1 ? 'this total' : 'these totals'}.`;
  return {
    note,
    numbers,
    reasons: [],
    places: together(places),
    tables: LISTS.filter((table) => behind[table].size),
    files: comparedFiles(store.catalog, offices[0]!.year, [], '', offices),
  };
}

/** The two boxes of a page. A number that we changed and that is still inconsistent stands only in the second. */
export interface NumberBoxes {
  changed: ChangedNumbers | null;
  inconsistent: InconsistentNumbers | null;
}

/** The places of both lists, each once. */
const together = (...lists: ReadonlyArray<readonly Page[]>): Page[] =>
  [...new Map(lists.flat().map((page) => [page.path, page])).values()].sort((a, b) => a.name.localeCompare(b.name));

/** `namesOwnCounts`: whether the places of the changed numbers are the ones with the state's own count, whose filed numbers are inconsistent. */
function boxes(inconsistent: InconsistentNumbers | null, changedAmong: (counts: readonly Count[]) => ChangedNumbers | null, namesOwnCounts = false): NumberBoxes {
  const marked = new Set(inconsistent?.numbers.map((n) => n.label));
  const both = inconsistent && changedAmong(COUNTS.filter((count) => marked.has(label(count))));
  return {
    changed: changedAmong(COUNTS.filter((count) => !marked.has(label(count)))),
    inconsistent: both
      ? {
          ...inconsistent,
          note: `${inconsistent.note} ${both.note}`,
          numbers: inconsistent.numbers.map((n) => {
            const change = both.numbers.find((c) => c.label === n.label);
            if (!change) return n;
            const chain = change.others.filter((o) => o.label !== 'What we use');
            const finalVal = change.others.find((o) => o.label === 'What we use')?.value;
            // Preserve ordered raw -> moved -> final chain without duplicating the state's own count.
            return {
              ...n,
              filed: change.filed,
              others: [
                ...chain,
                ...(finalVal !== undefined && !n.others.some((o) => o.label === OWN_COUNT)
                  ? [{ label: 'After our change', value: finalVal }]
                  : []),
                ...n.others,
              ],
            };
          }),
          reasons: [...inconsistent.reasons, ...both.reasons],
          ...(namesOwnCounts && both.places.length && { towns: together(inconsistent.towns ?? [], both.places) }),
        }
      : inconsistent,
  };
}

/** The page of each office of a state that has one: its town's, or else its county's. */
export function pagesOfOffices(store: CoreStore, stateAbbr: string, year: number): Map<Office, Page> {
  const pages = new Map<Office, Page>();
  for (const o of store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? []) {
    if (o.countyFips && store.countyYearMap.has(`${year}:${o.countyFips}`)) pages.set(o, { name: store.countiesByFips.get(o.countyFips)?.name ?? o.name, path: countyPath(stateAbbr, o.countyFips) });
  }
  for (const t of store.vcuByStateYear.get(`${year}:${stateAbbr}`) ?? []) {
    const office = store.officeOfTown.get(t);
    if (office) pages.set(office, { name: t.jurisdictionName, path: townPath(stateAbbr, t.canonicalGeoId) });
  }
  return pages;
}

export async function boxesOfTown(store: CoreStore, town: VcuJurisdictionRow, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const office = store.officeOfTown.get(town);
  const changes = await loadChanges(town.year);
  return boxes(inconsistent, (counts) => (office ? ofOffice(store, changes, office, counts, withArticle(town.jurisdictionName)) : null));
}

export async function boxesOfCounty(store: CoreStore, county: CountyYearRecord, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const changes = await loadChanges(county.year);
  if (offices.length === 1) return boxes(inconsistent, (counts) => ofOffice(store, changes, offices[0]!, counts, county.countyName));
  const pages = pagesOfOffices(store, county.stateAbbr, county.year);
  return boxes(inconsistent, (counts) => ofTotals(store, changes, offices, counts, county.countyName, pages));
}

export async function boxesOfState(store: CoreStore, stateAbbr: string, stateName: string, year: number, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const changes = await loadChanges(year);
  // Whole states can have changes in hundreds of offices. The page names the ones with the state's own count.
  const pages = new Map([...pagesOfOffices(store, stateAbbr, year)].filter(([office]) => office.official.size));
  return boxes(inconsistent, (counts) => ofTotals(store, changes, offices, counts, stateName, pages), true);
}
