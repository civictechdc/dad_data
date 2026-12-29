// What election offices wrote about the numbers that a page marks as inconsistent or unusual. The survey has a box for
// comments under each group of questions. A page quotes them, because an office can be wrong about its number too.
// The comments are the public table survey_office_comments, which also says which numbers each one is about.

import { cleanNumeric, str } from './analytics.js';
import { covers } from './errata-match.js';
import { columnsBehind, type HeldCount } from './held-back.js';
import { officeRow, type Office } from './offices.js';
import { loadOptionalParquetTable } from './sources.js';
import type { OfficeComment } from './types.js';

type Row = Record<string, unknown>;

interface Comment extends Omit<OfficeComment, 'offices'> {
  /** The survey columns that it is about. A name that ends in * stands for all that start that way. */
  numbers: string[];
}

const COLUMNS = ['eavs_row_id', 'questions', 'topic', 'numbers', 'comment', 'offices_with_same_comment'];
/** The table has a row for each of 460,000 comments. A page needs only those next to a marked or unusual number. */
const NEXT_TO_A_MARK = { above: ['numbers_marked', 'numbers_unusual'] };

const read = new WeakMap<Row[], Map<string, Comment[]>>();

/** One election's comments by survey row. Empty where the release has no such table. */
export async function loadComments(year: number): Promise<Map<string, Comment[]>> {
  const rows = await loadOptionalParquetTable('survey-office-comments', COLUMNS, { ...NEXT_TO_A_MARK, year });
  const last = read.get(rows);
  if (last) return last;
  const byOffice = new Map<string, Comment[]>();
  for (const r of rows) {
    const comment = { questions: str(r.questions), topic: str(r.topic), numbers: str(r.numbers).split(';'), words: str(r.comment), alike: cleanNumeric(r.offices_with_same_comment) ?? 1 };
    const before = byOffice.get(officeRow(r));
    if (before) before.push(comment);
    else byOffice.set(officeRow(r), [comment]);
  }
  read.set(rows, byOffice);
  return byOffice;
}

/** An office and the survey columns of its marked numbers. */
export interface Asked {
  office: Pick<Office, 'surveyRow' | 'name'>;
  columns: readonly string[];
}

/** The comments about these numbers, each text once. An office's own words come before those that many offices have. */
export function commentsOn(all: Map<string, Comment[]>, asked: readonly Asked[], isOneOffice: boolean): OfficeComment[] {
  const found = new Map<string, OfficeComment>();
  for (const { office, columns } of asked) {
    for (const { numbers, ...comment } of all.get(office.surveyRow) ?? []) {
      if (!columns.some((column) => numbers.some((pattern) => covers(pattern, column)))) continue;
      const key = `${comment.questions}|${comment.words}`;
      const same = found.get(key) ?? { ...comment, offices: [] };
      if (!isOneOffice && !same.offices.includes(office.name)) same.offices.push(office.name);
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
