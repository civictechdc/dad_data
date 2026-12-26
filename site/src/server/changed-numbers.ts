// Survey numbers that our tables changed: the federal file has them on another office's row or mixes up 0 and no
// answer, or they can't be an answer. A page shows each one as the file has it, next to what we use and why.
// The lists are the public tables survey_changed_values and survey_unanswered_numbers, which also hold the evidence.

import { comparedFiles } from './compared.js';
import type { CoreStore, CountyYearRecord } from './core-store.js';
import { COUNT_WORDS } from './held-back.js';
import { kindOf, OFFICE_COLUMNS, surveyNumber, type Count, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { ChangedNumbers, ChangeList, InconsistentNumbers, VcuJurisdictionRow } from './types.js';

const COLUMNS = ['eavs_row_id', 'Year', 'question', 'filed_number', 'number', 'reason', 'evidence'];

interface Change {
  filed: number | null;
  number: number | null;
  reasons: string[];
  evidence: string;
  tables: ChangeList[];
}

type Changes = Map<string, Map<Count, Change>>;

export const COUNT_OF = new Map(Object.entries(OFFICE_COLUMNS).map(([count, column]) => [column as string, count as Count]));
const COUNTS = [...COUNT_OF.values()];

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
export const SITE_QUESTIONS = { questions: [...COUNT_OF.keys()] };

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

/** The row's name ends in a number that tells rows with the same code and name apart. */
export const officeRow = (r: Row) => String(r.eavs_row_id).replace(/\|\d+$/, '');

/** The counts that the answer tables read as no answer, by survey row. */
export function unansweredCounts(rows: Row[]): Map<string, Count[]> {
  const counts = new Map<string, Count[]>();
  for (const r of rows) counts.set(officeRow(r), [...(counts.get(officeRow(r)) ?? []), COUNT_OF.get(String(r.question))!]);
  return counts;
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
    ofRow.set(count, {
      filed: before ? before.filed : (r.filed_number as number | null),
      number: (r.number as number | null | undefined) ?? null,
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
const LISTS: ChangeList[] = ['survey-changed-values', 'survey-unanswered-numbers'];
const PROBLEMS: Record<string, (year: number) => string> = {
  whole_state: zeros,
  parts_above_zero: zeros,
  other_numbers: zeros,
  above_total: (year) => `The federal survey file for ${year} has reasons for taking voters off the list that add up to more than everyone taken off.`,
  legal_minimum: (year) => `The federal survey file for ${year} has the same number of poll workers for each precinct or polling place in nearly all of the state, so it seems to be worked out and not counted.`,
  other_row: (year) => `The federal survey file for ${year} has some offices' numbers on other offices' rows.`,
  added_up_again: (year) => `The federal survey file for ${year} has totals that were added up with another office's numbers.`,
  zero_2006: (year) => `The federal survey file mixes up 0 and no answer in ${year}.`,
};
const problems = (reasons: string[], year: number) => [...new Set(reasons.flatMap((r) => PROBLEMS[r]?.(year) ?? []))].join(' ');

/** What we did with the numbers. */
const verb = (tables: ReadonlySet<ChangeList>, numbers: string) =>
  tables.has('survey-changed-values') ? `We changed ${numbers}` : `We read ${numbers} as no answer`;

/** What the file has, next to what we use. */
const line = (count: Count, filed: number | null, used: number | null) => ({
  label: label(count),
  filed: say(filed),
  others: [{ label: 'What we use', value: say(used) }],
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
    numbers: list.map(([count, c]) => line(count, c.filed, c.number)),
    reasons: [...byEvidence].map(([evidence, counts]) => (byEvidence.size === 1 ? evidence : `${label(counts[0]!)}${counts.slice(1).map((c) => `, ${words(c)}`).join('')}: ${evidence}`)),
    places: [],
    tables: [...tables],
    files: comparedFiles(store.catalog, office.year, [], '', [office]),
  };
}

/** What we did with the numbers of a place's offices, by how many offices. */
function didWith(behind: Record<ChangeList, ReadonlySet<Office>>, name: string): string {
  const [changed, unanswered] = LISTS.map((table) => behind[table].size) as [number, number];
  const offices = (n: number) => (n === 1 ? 'one office' : `${n.toLocaleString('en-US')} offices`);
  if (!unanswered) return `We changed numbers of ${offices(changed)} in ${name}`;
  return `We read numbers of ${offices(unanswered)} in ${name} as no answer${changed ? ` and changed numbers of ${offices(changed)}` : ''}`;
}

/** The totals that changed because numbers of their offices did. Numbers that only traded places inside don't count. */
function ofTotals(store: CoreStore, changes: Changes, offices: readonly Office[], counts: readonly Count[], name: string, towns: ReadonlyMap<Office, VcuJurisdictionRow>): ChangedNumbers | null {
  const behind: Record<ChangeList, Set<Office>> = { 'survey-changed-values': new Set(), 'survey-unanswered-numbers': new Set() };
  const reasons: string[] = [];
  const numbers = counts.flatMap((count) => {
    let used: number | null = null;
    let filed: number | null = null;
    const changed: Array<[Office, Change]> = [];
    for (const office of offices) {
      const number = surveyNumber(office, count);
      const change = changeOf(changes, office, count);
      if (change) changed.push([office, change]);
      const [before, after] = change ? [change.filed, change.number] : [number, number];
      if (after !== null) used = (used ?? 0) + after;
      if (before !== null) filed = (filed ?? 0) + before;
    }
    if (!changed.length || used === filed) return [];
    for (const [office, c] of changed) {
      reasons.push(...c.reasons);
      for (const table of c.tables) behind[table].add(office);
    }
    return [line(count, filed, used)];
  });
  if (!numbers.length) return null;
  const places = [...new Set(LISTS.flatMap((table) => [...behind[table]]))].flatMap((o) => (towns.has(o) ? [{ name: o.name, id: towns.get(o)!.canonicalGeoId }] : []));
  return {
    note: `${problems(reasons, offices[0]!.year)} ${didWith(behind, name)}, which changes ${numbers.length === 1 ? 'this total' : 'these totals'}.`,
    numbers,
    reasons: [],
    places: places.sort((a, b) => a.name.localeCompare(b.name)),
    tables: LISTS.filter((table) => behind[table].size),
    files: comparedFiles(store.catalog, offices[0]!.year, [], '', offices),
  };
}

/** The two boxes of a page. A number that we changed and that is still inconsistent stands only in the second. */
export interface NumberBoxes {
  changed: ChangedNumbers | null;
  inconsistent: InconsistentNumbers | null;
}

function boxes(inconsistent: InconsistentNumbers | null, changedAmong: (counts: readonly Count[]) => ChangedNumbers | null): NumberBoxes {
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
            return change ? { ...n, filed: change.filed, others: [{ label: 'After our change', value: change.others[0]!.value }, ...n.others] } : n;
          }),
          reasons: [...inconsistent.reasons, ...both.reasons],
        }
      : inconsistent,
  };
}

export async function boxesOfTown(store: CoreStore, town: VcuJurisdictionRow, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const office = store.officeOfTown.get(town);
  const changes = await loadChanges(town.year);
  return boxes(inconsistent, (counts) => (office ? ofOffice(store, changes, office, counts, town.jurisdictionName) : null));
}

export async function boxesOfCounty(store: CoreStore, county: CountyYearRecord, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const changes = await loadChanges(county.year);
  if (offices.length === 1) return boxes(inconsistent, (counts) => ofOffice(store, changes, offices[0]!, counts, county.countyName));
  const towns = new Map((store.vcuByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).flatMap((t) => (store.officeOfTown.has(t) ? [[store.officeOfTown.get(t)!, t] as const] : [])));
  return boxes(inconsistent, (counts) => ofTotals(store, changes, offices, counts, county.countyName, towns));
}

export async function boxesOfState(store: CoreStore, stateAbbr: string, stateName: string, year: number, inconsistent: InconsistentNumbers | null): Promise<NumberBoxes> {
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  const changes = await loadChanges(year);
  return boxes(inconsistent, (counts) => ofTotals(store, changes, offices, counts, stateName, new Map()));
}
