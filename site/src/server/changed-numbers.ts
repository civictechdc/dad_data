// Survey numbers that our tables changed because the federal file has them on another office's row, or mixes up 0
// and no answer. A page shows each one as the file has it, next to what we use and why.
// The list is the public table survey_changed_values, which also holds the evidence.

import type { CoreStore, CountyYearRecord } from './core-store.js';
import { COUNT_WORDS } from './held-back.js';
import { kindOf, OFFICE_COLUMNS, surveyNumber, type Count, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { ChangedNumbers, VcuJurisdictionRow } from './types.js';

const COLUMNS = ['eavs_row_id', 'Year', 'question', 'filed_number', 'number', 'reason', 'evidence'];

interface Change {
  filed: number | null;
  number: number | null;
  reason: string;
  evidence: string;
}

type Changes = Map<string, Map<Count, Change>>;

const COUNT_OF = new Map(Object.entries(OFFICE_COLUMNS).map(([count, column]) => [column as string, count as Count]));
const COUNTS = [...COUNT_OF.values()];

/** Counts that the list of wrong numbers has no words for. */
const MORE_WORDS: Partial<Record<Count, string>> = {
  abroadReturned: 'ballots sent back by military and overseas voters',
  abroadRejected: 'rejected ballots of military and overseas voters',
  provisionalCast: 'provisional ballots',
};
const words = (count: Count) => MORE_WORDS[count] ?? COUNT_WORDS[kindOf(count)];
const label = (count: Count) => words(count).charAt(0).toUpperCase() + words(count).slice(1);
const say = (n: number | null) => n?.toLocaleString('en-US') ?? 'No number';

const read = new WeakMap<Array<Record<string, unknown>>, Changes>();

/** One election's changed numbers, by survey row. Only the questions that the pages use. */
export async function loadChanges(year: number): Promise<Changes> {
  const rows = await loadOptionalParquetTable('survey-changed-values', COLUMNS, { year, questions: [...COUNT_OF.keys()] });
  let changes = read.get(rows);
  if (!changes) {
    changes = new Map();
    for (const r of rows) {
      // The row's name ends in a number that tells rows with the same code and name apart.
      const row = String(r.eavs_row_id).replace(/\|\d+$/, '');
      const ofRow = changes.get(row) ?? new Map<Count, Change>();
      changes.set(row, ofRow);
      ofRow.set(COUNT_OF.get(String(r.question))!, {
        filed: r.filed_number as number | null,
        number: r.number as number | null,
        reason: String(r.reason),
        evidence: String(r.evidence),
      });
    }
    read.set(rows, changes);
  }
  return changes;
}

const PROBLEMS: Record<string, (year: number) => string> = {
  other_row: (year) => `The federal survey file for ${year} has some offices' numbers on other offices' rows.`,
  added_up_again: (year) => `The federal survey file for ${year} has totals that were added up with another office's numbers.`,
  zero_2006: (year) => `The federal survey file mixes up 0 and no answer in ${year}.`,
};
const problems = (reasons: Iterable<string>, year: number) => [...new Set(reasons)].flatMap((r) => PROBLEMS[r]?.(year) ?? []).join(' ');

/** What the file has, next to what we use. */
const line = (count: Count, filed: number | null, used: number | null) => ({
  label: label(count),
  filed: say(filed),
  others: [{ label: 'What we use', value: say(used) }],
});

/** The changed numbers of a place with one office. */
function ofOffice(changes: Changes, office: Office, name: string): ChangedNumbers | null {
  const found = changes.get(office.surveyRow);
  if (!found) return null;
  const list = COUNTS.flatMap((count): Array<[Count, Change]> => (found.has(count) ? [[count, found.get(count)!]] : []));
  const byEvidence = new Map<string, Count[]>();
  for (const [count, { evidence }] of list) byEvidence.set(evidence, [...(byEvidence.get(evidence) ?? []), count]);
  return {
    note: `${problems(list.map(([, c]) => c.reason), office.year)} We changed ${list.length === 1 ? 'this number' : 'these numbers'} of ${name}.`,
    numbers: list.map(([count, c]) => line(count, c.filed, c.number)),
    reasons: [...byEvidence].map(([evidence, counts]) => (byEvidence.size === 1 ? evidence : `${label(counts[0]!)}${counts.slice(1).map((c) => `, ${words(c)}`).join('')}: ${evidence}`)),
    places: [],
  };
}

/** The totals that changed because numbers of their offices did. Numbers that only traded places inside don't count. */
function ofTotals(changes: Changes, offices: readonly Office[], counts: readonly Count[], name: string, towns: ReadonlyMap<Office, VcuJurisdictionRow>): ChangedNumbers | null {
  const behind = new Set<Office>();
  const reasons: string[] = [];
  const numbers = counts.flatMap((count) => {
    let used: number | null = null;
    let filed: number | null = null;
    const changed: Array<[Office, Change]> = [];
    for (const office of offices) {
      const number = surveyNumber(office, count);
      const change = changes.get(office.surveyRow)?.get(count);
      if (change) changed.push([office, change]);
      const before = change ? change.filed : number;
      if (number !== null) used = (used ?? 0) + number;
      if (before !== null) filed = (filed ?? 0) + before;
    }
    if (!changed.length || used === filed) return [];
    for (const [office, { reason }] of changed) {
      behind.add(office);
      reasons.push(reason);
    }
    return [line(count, filed, used)];
  });
  if (!numbers.length) return null;
  const places = [...behind].flatMap((o) => (towns.has(o) ? [{ name: o.name, id: towns.get(o)!.canonicalGeoId }] : []));
  return {
    note: `${problems(reasons, offices[0]!.year)} We changed numbers of ${behind.size === 1 ? 'one office' : `${behind.size} offices`} in ${name}, which changes ${numbers.length === 1 ? 'this total' : 'these totals'}.`,
    numbers,
    reasons: [],
    places: places.sort((a, b) => a.name.localeCompare(b.name)),
  };
}

export async function changedInTown(store: CoreStore, town: VcuJurisdictionRow): Promise<ChangedNumbers | null> {
  const office = store.officeOfTown.get(town);
  return office ? ofOffice(await loadChanges(town.year), office, town.jurisdictionName) : null;
}

export async function changedInCounty(store: CoreStore, county: CountyYearRecord): Promise<ChangedNumbers | null> {
  const offices = (store.officesByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).filter((o) => o.countyFips === county.fips);
  const changes = await loadChanges(county.year);
  if (offices.length === 1) return ofOffice(changes, offices[0]!, county.countyName);
  const towns = new Map((store.vcuByStateYear.get(`${county.year}:${county.stateAbbr}`) ?? []).flatMap((t) => (store.officeOfTown.has(t) ? [[store.officeOfTown.get(t)!, t] as const] : [])));
  return ofTotals(changes, offices, COUNTS, county.countyName, towns);
}

export async function changedInState(store: CoreStore, stateAbbr: string, stateName: string, year: number): Promise<ChangedNumbers | null> {
  const offices = store.officesByStateYear.get(`${year}:${stateAbbr}`) ?? [];
  return ofTotals(await loadChanges(year), offices, COUNTS, stateName, new Map());
}
