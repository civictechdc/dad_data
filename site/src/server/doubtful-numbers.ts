// Read the public review notes in both site builds. Match whole survey rows, never county prefixes.
// These rows supply explanations only. The survey and the existing exclusions decide which numbers are usable.
import { cleanNumeric, str } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { COUNT_OF, type Row } from './changed-numbers.js';
import { surveyColumnWords } from './errata-text.js';
import { officeCode } from './held-back.js';
import { officeRow } from './offices.js';
import { loadCorrections, loadDoubtfulRows, loadOptionalParquetTable } from './sources.js';

export type DoubtfulNumber = Readonly<{
  Year: number;
  State_Abbr: string;
  level: 'office' | 'state';
  eavs_row_id: string | null;
  question: string;
  number: number;
  evidence: string;
  reason: 'checked_one_by_one';
}>;

const key = (r: Row) => [r.Year, r.State_Abbr, r.level, r.eavs_row_id, r.question].join('|');

export function parseDoubtful(rows: readonly Record<string, string>[]): DoubtfulNumber[] {
  const notes: DoubtfulNumber[] = [];
  const seen = new Set<string>();
  for (const [i, r] of rows.entries()) {
    const id = str(r.eavs_row_id);
    if (id.startsWith('#') || !Object.values(r).some((v) => v.trim())) continue;
    const year = str(r.Year);
    const state = str(r.State_Abbr);
    const fips = str(r.FIPSCode);
    const question = str(r.question);
    const number = cleanNumeric(str(r.number));
    const evidence = str(r.unusual);
    // The CSV stores the jurisdiction name and sequence in the ID. Only a blank office AND code mean a total.
    const [cycle, abbr, code, name, sequence, extra] = id.split('|');
    const validPlace = id
      ? cycle === year && abbr === state && name?.trim() && officeCode(code, name) === officeCode(fips, name)
        && /^[1-9]\d*$/.test(sequence ?? '') && extra === undefined
      : !fips && !str(r.Jurisdiction_Name);
    if (!Object.hasOwn(r, 'eavs_row_id') || !Object.hasOwn(r, 'FIPSCode') || !validPlace || !/^\d{4}$/.test(year) || !/^[A-Z]{2}$/.test(state) || !evidence ||
        number === null || !Number.isSafeInteger(number) || !(COUNT_OF.has(question) || surveyColumnWords(question))) {
      throw new Error(`Invalid doubtful_numbers.csv record ${i + 1}. Check the survey row, question, count and explanation.`);
    }
    const note: DoubtfulNumber = {
      Year: Number(year), State_Abbr: state, level: id ? 'office' : 'state', eavs_row_id: id || null,
      question, number, evidence, reason: 'checked_one_by_one',
    };
    if (seen.has(key(note))) throw new Error(`Duplicate doubtful_numbers.csv record for ${key(note)}`);
    seen.add(key(note));
    notes.push(note);
  }
  return notes;
}

let parsed: DoubtfulNumber[] | undefined;
const allNotes = () => parsed ??= parseDoubtful(loadDoubtfulRows());
export const doubtfulForYear = (year: number) => allNotes().filter((n) => n.Year === year);

/** The released unusual-number table already includes reviews up to its build date. Preserve its comparisons. */
export function mergeDoubtful(published: Row[], reviewed: readonly DoubtfulNumber[]): Row[] {
  const byCell = new Map(published.map((row) => [key(row), row]));
  for (const note of reviewed) {
    const cell = key(note);
    const existing = byCell.get(cell);
    if (existing && cleanNumeric(existing.number) !== note.number) continue;
    byCell.set(cell, { ...existing, ...note });
  }
  return [...byCell.values()];
}

// Office counts and death removals already have value checks in unusual-numbers.ts. Check the other
// survey questions against the same release, reading only the named offices for all years in one pass.
const needsSurvey = (n: DoubtfulNumber) => n.level === 'office' && !COUNT_OF.has(n.question) && n.question !== 'remov_death';

export function matchingNotes(reviewed: readonly DoubtfulNumber[], survey: Row[], corrections: Row[]): DoubtfulNumber[] {
  const byId = new Map(survey.map((row) => [officeRow(row), row]));
  const excluded = blankedNumbers(corrections, [...new Set(reviewed.map((n) => n.question))]);
  return reviewed.filter((n) => {
    if (n.level === 'state') return !excluded.inTotal(n.Year, n.State_Abbr).has(n.question);
    const row = byId.get(n.eavs_row_id!);
    const [, , fipsCode = '', jurisName = ''] = n.eavs_row_id!.split('|');
    const rowKey = row ?? { Year: n.Year, State_Abbr: n.State_Abbr, FIPSCode: fipsCode, Jurisdiction_Name: jurisName };
    if (excluded.onRow(rowKey).has(n.question) || excluded.inTotal(n.Year, n.State_Abbr).has(n.question)) return false;
    if (/^\d{5}/.test(fipsCode) && excluded.inTotal(n.Year, fipsCode.slice(0, 5)).has(n.question)) return false;
    if (!needsSurvey(n)) return true;
    return Boolean(row && cleanNumeric(row[n.question]) === n.number);
  });
}

const checked = new WeakMap<Row[], DoubtfulNumber[]>();

/** Loads all `matchingNotes`-verified manual reviews across every election year (cached on timeseries). */
export async function loadAllDoubtful(): Promise<DoubtfulNumber[]> {
  const notes = allNotes();
  const extra = notes.filter(needsSurvey);
  const ids = new Set(extra.map((n) => n.eavs_row_id));
  const columns = [...new Set(extra.map((n) => n.question))];
  const survey = await loadOptionalParquetTable('timeseries',
    ['Year', 'State_Abbr', 'eavs_row_id', 'FIPSCode', 'Jurisdiction_Name', ...columns],
    { optionalColumns: columns, only: { name: 'reviewed offices', needs: ['eavs_row_id'], keeps: (r) => ids.has(officeRow(r)) } });
  let matches = checked.get(survey);
  if (!matches) {
    matches = matchingNotes(notes, survey, loadCorrections());
    checked.set(survey, matches);
  }
  return matches;
}

export async function loadDoubtful(year: number): Promise<DoubtfulNumber[]> {
  return (await loadAllDoubtful()).filter((n) => n.Year === year);
}
