// What election offices wrote about the numbers that a page marks as inconsistent or unusual. The survey has a box for
// comments under each group of questions. A page quotes them, because an office can be wrong about its number too.
// The comments are the public table survey_office_comments, which also says which numbers each one is about.

import { cleanNumeric, officeName, str } from './analytics.js';
import { doubtfulForYear } from './doubtful-numbers.js';
import { covers } from './errata-match.js';
import { columnsBehind, type HeldCount } from './held-back.js';
import { officeRow, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { OfficeComment, StateComment } from './types.js';

type Row = Record<string, unknown>;

interface Comment extends Omit<OfficeComment, 'offices'> {
  /** The survey columns that it is about. A name that ends in * stands for all that start that way. */
  numbers: string[];
}

const COLUMNS = ['eavs_row_id', 'questions', 'topic', 'numbers', 'comment', 'offices_with_same_comment'];

const read = new WeakMap<Row[], Map<string, Comment[]>>();

const patternsOf = (r: Row): string[] => str(r.numbers).split(';');
const isAbout = (patterns: readonly string[], columns: readonly string[]) => columns.some((column) => patterns.some((pattern) => covers(pattern, column)));

/** Whether a comment stands next to a marked or an unusual number. The table has 460,000 comments, and a page needs only those. */
export function isNeeded(unusual: Row[]): (comment: Row) => boolean {
  const columns = new Map<string, string[]>();
  for (const r of unusual.filter((u) => u.eavs_row_id != null)) columns.set(officeRow(r), [...(columns.get(officeRow(r)) ?? []), str(r.question)]);
  return (r) => Number(r.numbers_marked) > 0 || isAbout(patternsOf(r), columns.get(officeRow(r)) ?? []);
}

/** One election's comments by survey row. Empty where the release has no such table. */
export async function loadComments(year: number): Promise<Map<string, Comment[]>> {
  const unusual = await loadOptionalParquetTable('survey-unusual-numbers', ['eavs_row_id', 'question'], { year });
  const rows = await loadOptionalParquetTable('survey-office-comments', COLUMNS, {
    year,
    only: { name: 'next to a marked or unusual number', needs: ['eavs_row_id', 'numbers', 'numbers_marked'], keeps: isNeeded([...unusual, ...doubtfulForYear(year)]) },
  });
  const last = read.get(rows);
  if (last) return last;
  const byOffice = new Map<string, Comment[]>();
  for (const r of rows) {
    const comment = { questions: str(r.questions), topic: str(r.topic), numbers: patternsOf(r), words: str(r.comment), alike: cleanNumeric(r.offices_with_same_comment) ?? 1 };
    const before = byOffice.get(officeRow(r));
    if (before) before.push(comment);
    else byOffice.set(officeRow(r), [comment]);
  }
  read.set(rows, byOffice);
  return byOffice;
}

/** What states wrote about these columns for the whole state: words that more than half of a state's offices filed. */
export async function commentsOfStates(
  year: number,
  officesByState: ReadonlyMap<string, number>,
  columns: readonly string[],
  load: typeof loadOptionalParquetTable = loadOptionalParquetTable,
): Promise<Map<string, StateComment[]>> {
  const found = new Map<string, StateComment[]>();
  if (!officesByState.size) return found;
  const states = [...officesByState.keys()].sort();
  const rows = await load<Row>('survey-office-comments', ['State_Abbr', ...COLUMNS], {
    year,
    only: {
      name: `about ${columns.join(', ')} in ${states.join(', ')}`,
      needs: ['State_Abbr', 'numbers'],
      keeps: (r) => officesByState.has(str(r.State_Abbr)) && isAbout(patternsOf(r), columns),
    },
  });
  for (const r of rows) {
    const comment = { questions: str(r.questions), topic: str(r.topic), words: str(r.comment), offices: [], alike: cleanNumeric(r.offices_with_same_comment) ?? 1, year };
    const state = str(r.State_Abbr);
    if (!comment.words || 2 * comment.alike <= (officesByState.get(state) ?? Infinity)) continue;
    const before = found.get(state) ?? [];
    if (!before.some((c) => c.questions === comment.questions && c.words === comment.words)) found.set(state, [...before, comment]);
  }
  return found;
}

/** An office and the survey columns of its marked numbers. */
export interface Asked {
  office: Pick<Office, 'name' | 'stateAbbr' | 'surveyRow'>;
  columns: readonly string[];
}

/** The comments about these numbers, each text once. An office's own words come before those that many offices have. */
export function commentsOn(all: Map<string, Comment[]>, asked: readonly Asked[], isOneOffice: boolean): OfficeComment[] {
  const found = new Map<string, OfficeComment>();
  for (const { office, columns } of asked) {
    for (const { numbers, ...comment } of all.get(office.surveyRow) ?? []) {
      if (!isAbout(numbers, columns)) continue;
      const key = `${comment.questions}|${comment.words}`;
      const same = found.get(key) ?? { ...comment, offices: [] };
      if (!isOneOffice && !same.offices.includes(officeName(office))) same.offices.push(officeName(office));
      found.set(key, same);
    }
  }
  return [...found.values()].sort(
    (a, b) => a.alike - b.alike || a.questions.localeCompare(b.questions, 'en', { numeric: true }) || a.words.localeCompare(b.words),
  );
}

/** Loads one election's comments only when at least one office has marked or unusual columns. */
export async function commentsForAsked(
  asked: readonly Asked[],
  year: number,
  isOneOffice: boolean,
  loadCommentsFn: (year: number) => Promise<Map<string, Comment[]>> = loadComments,
): Promise<OfficeComment[]> {
  if (!asked.some((a) => a.columns.length > 0)) return [];
  return commentsOn(await loadCommentsFn(year), asked, isOneOffice);
}

/** Comments on a place's inconsistent numbers. Multi-office state pages point to each place instead of quoting here. */
export async function commentsForInconsistent(
  year: number,
  offices: readonly Office[],
  counts: readonly HeldCount[],
  isStatePage: boolean,
  loadCommentsFn: (year: number) => Promise<Map<string, Comment[]>> = loadComments,
): Promise<OfficeComment[]> {
  const isOneOffice = offices.length === 1;
  if (!isOneOffice && isStatePage) return [];
  const asked = offices.map((office) => ({
    office,
    columns: columnsBehind(isOneOffice ? counts : counts.filter((count) => office.held.has(count))),
  }));
  return commentsForAsked(asked, year, isOneOffice, loadCommentsFn);
}
