// Why mail ballots were rejected, from every reason the federal survey asks about and every reason an
// office wrote in itself. The county answer table keeps only three of them, so this reads the survey table.

import { cleanNumeric, normalizeFips } from './analytics.js';
import { blankedNumbers } from './blanked-numbers.js';
import { str } from './core-store.js';
import { loadDoubtful, mergeDoubtful } from './doubtful-numbers.js';
import { countOf } from './narrative.js';
import { isEligibleMailReasonCounts } from './site-integrity.js';
import { loadCorrections, loadOptionalParquetTable, loadParquetTable } from './sources.js';
import { mailRejectionsUnsure } from './state-rate-math.js';

export interface MailReason {
  key: string;
  count: number;
  /** Finishes "3 in every 100 rejected ballots ...". */
  clause: string;
  /** Question number in the 2024 survey, or null for one that survey no longer asks. */
  item: string | null;
  /** False for "other" and other catch-alls, which don't say why. */
  specific: boolean;
  /** Set for a count on the list of unusual numbers: what the office's other surveys have, or '' where that can't be said. */
  unusual?: string;
}

export interface MailReasonKind {
  key: string;
  column: string;
  item: string | null;
  clause: string;
  label: string;
}

/** The survey's own list. Wording follows the 2024 questionnaire, C9b to C9q. */
export const MAIL_REASONS: MailReasonKind[] = [
  { key: 'late', column: 'mail_rej_late', item: 'C9b', clause: 'arrived too late', label: 'Arrived too late' },
  { key: 'unsigned', column: 'mail_rej_novotersign', item: 'C9c', clause: 'had no voter signature', label: 'No voter signature' },
  { key: 'no-witness', column: 'mail_rej_nowitnsign', item: 'C9d', clause: 'had no witness signature', label: 'No witness signature' },
  { key: 'mismatch', column: 'mail_rej_nomatchsign', item: 'C9e', clause: "had a signature that didn't match or was incomplete", label: 'Signature did not match or was incomplete' },
  { key: 'unofficial-envelope', column: 'mail_rej_unofenvel', item: 'C9f', clause: 'came in an unofficial envelope', label: 'Unofficial envelope' },
  { key: 'missing-ballot', column: 'mail_rej_missballot', item: 'C9g', clause: 'were missing from the envelope', label: 'No ballot in the envelope' },
  { key: 'no-secrecy-envelope', column: 'mail_rej_nosecrenvel', item: 'C9h', clause: 'were not in the required secrecy envelope', label: 'No secrecy envelope' },
  { key: 'several-ballots', column: 'mail_rej_multballot', item: 'C9i', clause: 'shared an envelope with another ballot', label: 'Several ballots in one envelope' },
  { key: 'unsealed', column: 'mail_rej_unsealenvel', item: 'C9j', clause: 'came in an unsealed envelope', label: 'Envelope not sealed' },
  { key: 'no-postmark', column: 'mail_rej_postmark', item: 'C9k', clause: 'had no required postmark', label: 'No required postmark' },
  { key: 'no-address', column: 'mail_rej_noaddress', item: 'C9l', clause: 'had no home address on the envelope', label: 'No home address on the envelope' },
  { key: 'died', column: 'mail_rej_death', item: 'C9m', clause: 'were from voters who had died', label: 'Voter had died' },
  { key: 'already-voted', column: 'mail_rej_othcounted', item: 'C9n', clause: 'were from voters who already had another ballot accepted', label: 'Another ballot was already accepted' },
  { key: 'no-document', column: 'mail_rej_noreqdoc', item: 'C9o', clause: 'came without a required document, such as ID', label: 'Required document missing, such as ID' },
  { key: 'not-eligible', column: 'mail_rej_ineligible', item: 'C9p', clause: 'were from people not eligible to vote there', label: 'Voter not eligible there' },
  { key: 'no-application', column: 'mail_rej_noapp', item: 'C9q', clause: 'had no ballot application on record', label: 'No ballot application on record' },
  { key: 'no-official-signature', column: 'mail_rej_noeosign', item: null, clause: 'had no election official signature', label: 'No election official signature' },
];

const WRITE_INS = [1, 2, 3, 4].map((i) => ({ count: `mail_rej_oth${i}`, text: `mail_rej_oth${i}_str` }));
const WRITE_IN_ITEMS = 'C9r–C9t';

const REASON_COUNTS = [...MAIL_REASONS.map((r) => r.column), ...WRITE_INS.map((w) => w.count)];
const COUNTS = ['mail_rej_tot', ...REASON_COUNTS];
const MAIL_CHECK_COLS = ['mail_trans_tot', 'mail_ret', 'mail_count', 'turnout_mail'] as const;
const COLUMNS = ['Year', 'State_Abbr', 'eavs_row_id', 'FIPSCode', 'Jurisdiction_Name', 'county_fips', ...MAIL_CHECK_COLS, ...COUNTS, ...WRITE_INS.map((w) => w.text)];

export type Row = Record<string, unknown>;

/** Each office's row of a survey, with `unusual`: what its other surveys have, for each of its `questions` on the list of unusual numbers. */
export async function loadReasonRows(year: number, columns: string[], questions: string[]): Promise<Row[]> {
  const [rows, listed, checked] = await Promise.all([
    loadParquetTable('timeseries', columns, { year }),
    loadOptionalParquetTable('survey-unusual-numbers',
      ['Year', 'level', 'eavs_row_id', 'State_Abbr', 'question', 'number', 'lowest_other', 'highest_other', 'other_surveys'], { questions, year }),
    loadDoubtful(year),
  ]);
  return withUnusual(rows, mergeDoubtful(listed, checked), questions);
}

export const loadMailReasonRows = (year: number): Promise<Row[]> => loadReasonRows(year, COLUMNS, REASON_COUNTS);

export function withUnusual(rows: Row[], unusual: Row[], questions: string[] = REASON_COUNTS): Row[] {
  const byOffice = new Map<string, Array<{ question: string; number: number; others: string }>>();
  for (const u of unusual) {
    const id = str(u.eavs_row_id);
    const question = str(u.question);
    const number = cleanNumeric(u.number);
    if (!id || u.level !== 'office' || number === null || !questions.includes(question)) continue;
    const lowest = cleanNumeric(u.lowest_other);
    const highest = cleanNumeric(u.highest_other);
    const surveys = cleanNumeric(u.other_surveys);
    const others = lowest === null || highest === null || lowest > highest || !surveys ? ''
      : `${lowest === highest ? lowest.toLocaleString('en-US') : `${lowest.toLocaleString('en-US')} to ${highest.toLocaleString('en-US')}`} in ${countOf(surveys, 'other survey')} with a number`;
    const list = byOffice.get(id);
    const item = { question, number, others };
    if (list) list.push(item);
    else byOffice.set(id, [item]);
  }
  return rows.map((r) => {
    const id = str(r.eavs_row_id);
    const found = id ? byOffice.get(id) : undefined;
    if (!found) return { ...r, unusual: undefined };
    const matched: Record<string, string> = {};
    for (const { question, number, others } of found) {
      if (cleanNumeric(r[question]) === number) matched[question] = others;
    }
    return { ...r, unusual: Object.keys(matched).length ? matched : undefined };
  });
}

/** Longer write-ins are lists of several reasons run together. */
const MAX_WRITE_IN = 70;
const CATCH_ALL = /\bother\b|not specified|unspecified|no specific|no reason|misc|various|remaining|\bmix\b/i;

function writeIn(text: string, count: number, item: string): MailReason {
  const specific = /[a-z]/i.test(text) && text.length <= MAX_WRITE_IN && !CATCH_ALL.test(text);
  const words = text.toLowerCase().replace(/[.\s]+$/, '').replace(/\b(id|usps|dmv|ssn)\b/g, (w) => w.toUpperCase());
  return specific
    ? { key: `own:${words}`, count, clause: `were marked “${words}” by the county`, item, specific }
    : { key: 'other', count, clause: 'were marked “other” or with a mix of reasons', item, specific };
}

/** The questions of a survey's list of reasons: the list itself, and the lines for an office's own words. */
export interface ReasonQuestions {
  kinds: readonly MailReasonKind[];
  writeIns: ReadonlyArray<{ count: string; text: string }>;
  writeInItems: string;
}

/** Adds one office's reasons to those of its county. */
export function addReasons(own: Map<string, MailReason>, r: Row, { kinds, writeIns, writeInItems }: ReasonQuestions): void {
  const unusual = (r.unusual ?? {}) as Record<string, string | undefined>;
  const add = (reason: MailReason, column: string) => {
    const known = own.get(reason.key);
    const others = unusual[column];
    if (!known) own.set(reason.key, { ...reason, ...(others !== undefined && { unusual: others }) });
    else {
      known.count += reason.count;
      // What one office's other surveys have says nothing about the sum.
      if (others !== undefined || known.unusual !== undefined) known.unusual = '';
    }
  };
  for (const { key, column, item, clause } of kinds) {
    const count = cleanNumeric(r[column]);
    if (count !== null) add({ key, count, clause, item, specific: true }, column);
  }
  for (const w of writeIns) {
    const count = cleanNumeric(r[w.count]);
    if (count) add(writeIn(str(r[w.text]), count, writeInItems), w.count);
  }
}

const MAIL_QUESTIONS: ReasonQuestions = { kinds: MAIL_REASONS, writeIns: WRITE_INS, writeInItems: WRITE_IN_ITEMS };

export const validFips = (raw: unknown): string => {
  const fips = normalizeFips(raw);
  return /^\d{5}$/.test(fips) ? fips : '';
};

/**
 * Adds up each county's reasons across its election offices for its latest year in `rows`, largest first.
 * The key is the 5-digit county code. `total` is the county's rejected ballots in the same rows, so a caller
 * can check that it is reading the same report as the rest of the site. A county isn't in here if the list of
 * corrections leaves out its total, or any of these numbers from one of its offices: the rest wouldn't be all
 * of its reasons. An unusual number stays, marked.
 */
export interface MailReasonsPartition {
  valid: Map<string, { year: number | null; total: number; reasons: MailReason[] }>;
  /** `${year}:${fips}` keys rejected by full-reason blanking/consistency checks so callers scrub mart2 reason columns too. */
  rejected: Set<string>;
}

/**
 * Adds up each county's reasons across its election offices for its latest year in `rows`, largest first,
 * and also records every `${year}:${fips}` key rejected by full-reason blanking or sum checks (B8).
 */
export function partitionMailReasonsByCounty(
  rows: Row[],
  corrections = rows.length ? loadCorrections() : [],
): MailReasonsPartition {
  const blanked = blankedNumbers(corrections, COUNTS);
  const incomplete = new Set<string>();
  const latestYear = new Map<string, number | null>();
  const byCountyYear = new Map<string, { year: number | null; total: number; returned: number | null; reasons: Map<string, MailReason> }>();
  for (const r of rows) {
    const fips = validFips(r.county_fips);
    if (!fips) continue;
    const year = cleanNumeric(r.Year);
    const key = `${year ?? ''}:${fips}`;
    const prev = latestYear.get(fips);
    if (prev === undefined || (year !== null && (prev === null || year > prev))) latestYear.set(fips, year);
    if (blanked.onRow(r).size || (year !== null && blanked.inTotal(year, fips).size)) incomplete.add(key);
    const sent = cleanNumeric(r.mail_trans_tot);
    const returned = cleanNumeric(r.mail_ret);
    const counted = cleanNumeric(r.mail_count);
    const rejected = cleanNumeric(r.mail_rej_tot);
    const voters = cleanNumeric(r.turnout_mail);
    if (
      returned !== null &&
      mailRejectionsUnsure(year ?? 0, str(r.State_Abbr).toUpperCase(), { sent, returned, counted, rejected, voters })
    ) {
      incomplete.add(key);
    }
    const own = byCountyYear.get(key) ?? { year, total: 0, returned: null, reasons: new Map<string, MailReason>() };
    byCountyYear.set(key, own);
    own.total += rejected ?? 0;
    if (returned !== null) own.returned = (own.returned ?? 0) + returned;
    addReasons(own.reasons, r, MAIL_QUESTIONS);
  }
  const valid = new Map<string, { year: number | null; total: number; reasons: MailReason[] }>();
  const rejected = new Set<string>();
  for (const [fips, year] of latestYear) {
    const key = `${year ?? ''}:${fips}`;
    if (incomplete.has(key)) {
      rejected.add(key);
      continue;
    }
    const entry = byCountyYear.get(key);
    if (!entry) continue;
    const reasons = [...entry.reasons.values()].sort((a, b) => b.count - a.count);
    const reasonSum = reasons.reduce((sum, item) => sum + item.count, 0);
    if (
      reasons.length > 0 &&
      (entry.total === 0
        ? reasonSum > 0
        : !isEligibleMailReasonCounts({ returned: entry.returned, rejected: entry.total, reasonSum }))
    ) {
      rejected.add(key);
      continue;
    }
    valid.set(fips, { year, total: entry.total, reasons });
  }
  return { valid, rejected };
}

export function mailReasonsByCounty(
  rows: Row[],
  corrections = rows.length ? loadCorrections() : [],
): Map<string, { year: number | null; total: number; reasons: MailReason[] }> {
  return partitionMailReasonsByCounty(rows, corrections).valid;
}

/** Populates `mailRejReasons` for valid counties and scrubs mart2 reason columns where full-reason checks fail (B8). */
export function applyMailReasonsToCounties(
  countyYearMap: ReadonlyMap<string, { mailRej: number | null; mailRejLate: number | null; mailRejNoSig: number | null; mailRejMismatch: number | null; mailRejReasons: MailReason[] | null }>,
  rows: Row[],
): void {
  const { valid, rejected } = partitionMailReasonsByCounty(rows);
  for (const [fips, { year, total, reasons }] of valid) {
    const rec = year === null ? undefined : countyYearMap.get(`${year}:${fips}`);
    // Rows that add up to another total are from a county the answer table corrected or put together differently.
    if (rec && rec.mailRej === total) rec.mailRejReasons = reasons;
  }
  for (const key of rejected) {
    const rec = countyYearMap.get(key);
    if (rec) rec.mailRejLate = rec.mailRejNoSig = rec.mailRejMismatch = rec.mailRejReasons = null;
  }
}
